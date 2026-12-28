"""Tests of the search of the network for the cameras a hub lists.

The hub is the camera hub of the fixtures that lists two cameras apart from
its child list, set up for real against its wire fake. The cameras that
answer the search are devices around the discovery fake, each describing
itself as the camera the hub lists does when it is reached directly: with
the MAC address the hub lists it with, or with the identifier the hub lists
it under and another address. The search, its datagrams and its waits go
through the discovery fake, so that no socket is opened and no wait is
real, and time moves with the freezer.

Home Assistant is on the network of the hub unless a test says otherwise:
its one adapter is then patched onto that network, which the limited
broadcast reaches. On the network of the tests instead, the hub is outside
every network of Home Assistant and has its /24 network swept.

The flows the search starts are those of the config flow, recorded with
their data and their first result as Home Assistant starts them. The
search itself is read through its public counters and its diagnostics,
and through the few private attributes that tell its timer and its queue.
"""

import asyncio
from collections.abc import Callable, Generator
from datetime import timedelta
from ipaddress import IPv4Address, IPv4Network
from itertools import islice
import logging
import re
from typing import Any, Final
from unittest.mock import AsyncMock, patch

from aiohttp import ClientConnectionError
from custom_components.tapo_kasa import discovery as discovery_module
from custom_components.tapo_kasa.client import (
    JsonObject,
    TapoKasaEncryption,
    catalog,
    probe,
)
from custom_components.tapo_kasa.const import DOMAIN, MANUFACTURER
from custom_components.tapo_kasa.diagnostics import async_get_config_entry_diagnostics
from custom_components.tapo_kasa.discovery import TapoKasaCameraSearch
from custom_components.tapo_kasa.identity import link_identifier, mac_identifier
from freezegun.api import FrozenDateTimeFactory
from hypothesis import given, strategies as st
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components import network
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_IGNORE,
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MAC,
    CONF_NAME,
    CONF_PASSWORD,
    EVENT_HOMEASSISTANT_STARTED,
    Platform,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.util import dt as dt_util

from .conftest import (
    ENTRY_ID,
    GARDEN_APART,
    GENERAL_HUB,
    HUB_CAMERA_ID,
    HUB_FIXTURE,
    INTEGRATION_LOGGER,
    PORCH_APART,
    SHED_APART,
    STREAM_ACCOUNT,
    advance,
    async_add_own_entry,
    entered_states,
    entry_data,
    identity,
    lensed_entries,
    logged,
    own_device,
    setup_integration,
    unexpected_warnings,
    wire_of,
)
from .fake_device import FakeDevice, fixture_content, general_entries, listed_entries
from .wire_discovery import (
    CAMERA,
    CHIME,
    DISCOVERY_PORTS,
    HUB,
    LIMITED_BROADCAST,
    DiscoveryNeighbour,
    DiscoveryWire,
    answer,
    description,
)
from .wire_passthrough import HOST, PASSWORD

# Network of the hub, whose address is HOST, and the half of it above the
# hub, on which Home Assistant leaves the hub outside its networks while it
# reaches the devices of that half by broadcast.
HUB_NETWORK: Final = IPv4Network("192.0.2.0/24")
UPPER_HALF: Final = IPv4Network("192.0.2.128/25")

# Network of the addresses carriers share between their customers, which are
# not private ones and which no host of the internet has.
SHARED_NETWORK: Final = IPv4Network("100.64.0.0/24")

# Hosts of the sweep of the network of the hub: every host of its /24 but
# the hub itself.
SWEPT_HOSTS: Final = tuple(
    str(address) for address in HUB_NETWORK.hosts() if str(address) != HOST
)

# Addresses at which the cameras the hub lists answer, and the one of a
# battery camera in the half of the network Home Assistant is on.
GARDEN_HOST: Final = "192.0.2.61"
PORCH_HOST: Final = "192.0.2.62"
SHED_HOST: Final = "192.0.2.63"
SLEEPER_HOST: Final = "192.0.2.200"

# Address from which a device poses as a camera the hub lists, and those of
# one that answers each search from another one, in the half of the network
# Home Assistant may be on.
FORGER_HOST: Final = "192.0.2.71"
FORGED_HOSTS: Final = ("192.0.2.171", "192.0.2.172")

# Address at which the battery camera the hub relays in its child list
# answers.
RELAYED_HOST: Final = "192.0.2.64"

# Name of the hub, as the entry of its fixture is titled.
HUB_TITLE: Final = "Hallway base"

# Logger of the search.
LOGGER: Final = f"{INTEGRATION_LOGGER}.discovery"

# Records of an answer under the address of a device the hub lists that offers
# nothing: one that does not match the camera, and any other.
MISMATCH: Final = (
    logging.DEBUG,
    f"Ignoring an answer for a device {HUB_TITLE} lists, which does not match it",
)
NOTHING_TO_OFFER: Final = (
    logging.DEBUG,
    f"Nothing to offer for an answer of a device {HUB_TITLE} lists",
)

# Time between two searches, and least time between two periodic sweeps.
SEARCH_INTERVAL: Final = timedelta(minutes=15)
SWEEP_INTERVAL: Final = timedelta(hours=6)

# Waits of a search: between two datagrams, and for the answers.
SPACING: Final = 0.05
WINDOW: Final = 2.0

# Time a test lets pass for a refresh of the hub, which reads its lists.
REFRESH: Final = timedelta(seconds=30)

# Time a test lets pass for an attempt of an entry in setup retry, more
# than the longest wait of its first attempts.
ATTEMPT: Final = timedelta(seconds=30)

# Number of refreshes after which the hub leaves a camera it no longer
# lists.
UNLISTING_REFRESHES: Final = 3

# Third camera the hub may list apart, as its entry in the list.
SHED_ENTRY: Final = {
    "device_id": SHED_APART,
    "mac": "02-00-00-00-C2-62",
    "alias": "Shed camera",
}

# Devices of other families around the hub, with the address they announce.
OTHER_HOSTS: Final = {
    "chime": "192.0.2.81",
    "hub": "192.0.2.82",
    "camera": "192.0.2.83",
    "plug": "192.0.2.84",
    "doorbell": "192.0.2.85",
    "zero": "192.0.2.86",
}
OTHER_MACS: Final = {
    "chime": "00-00-5E-00-53-81",
    "hub": "00-00-5E-00-53-82",
    "camera": "00-00-5E-00-53-83",
    "plug": "00-00-5E-00-53-84",
    "doorbell": "00-00-5E-00-53-85",
    "zero": "00-00-00-00-00-00",
}

# Second camera hub: its address, its entry and the MAC address it reports.
SECOND_HOST: Final = "192.0.2.20"
SECOND_ENTRY_ID: Final = "01KTAPOKASASECONDHUB000001"
SECOND_MAC: Final = "00-00-5E-00-53-A5"

# Record of the devices of the hub entry, as the storage keeps it.
RECORD: Final = f"{DOMAIN}.{ENTRY_ID}"
RECORD_VERSION: Final = 1

# Unique id of an entry that claims a camera through the root identifier
# its registry device carries.
ROOT_ID: Final = "00:00:5e:00:53:99"


@pytest.fixture(name="fixture_name")
def fixture_name_fixture() -> str:
    """Set up the camera hub that lists two cameras apart."""
    return GENERAL_HUB


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Set up no platform: the search is about the entries and the devices."""
    return []


@pytest.fixture(name="adapter_network")
def adapter_network_fixture() -> IPv4Network | None:
    """Return the network of the adapter of Home Assistant, None for the one of the tests."""
    return HUB_NETWORK


@pytest.fixture(autouse=True)
def adapters_fixture(
    discovery: DiscoveryWire, adapter_network: IPv4Network | None
) -> Generator[None]:
    """Put the one adapter of Home Assistant on its network, if it is not the one of the tests.

    The limited broadcast reaches the devices of that network, and the
    network integration reports that broadcast address alone, as it does
    for a single default interface.
    """
    if adapter_network is None:
        yield
        return
    discovery.local_network = adapter_network
    with (
        patch.object(
            network,
            "async_get_adapters",
            AsyncMock(return_value=[_adapter(adapter_network)]),
        ),
        patch.object(
            network,
            "async_get_ipv4_broadcast_addresses",
            AsyncMock(return_value={IPv4Address(LIMITED_BROADCAST)}),
        ),
    ):
        yield


@pytest.fixture(name="started")
def started_fixture(
    hass: HomeAssistant,
) -> Generator[list[tuple[dict[str, Any], ConfigFlowResult]]]:
    """Record each flow of integration discovery Home Assistant starts, with its first result."""
    started: list[tuple[dict[str, Any], ConfigFlowResult]] = []
    init = hass.config_entries.flow.async_init

    async def recorded(
        handler: str, *, context: dict[str, Any] | None = None, data: Any = None
    ) -> ConfigFlowResult:
        """Start a flow and record it when the search started it."""
        result = await init(handler, context=context, data=data)
        if (context or {}).get("source") == SOURCE_INTEGRATION_DISCOVERY:
            started.append((data, result))
        return result

    with patch.object(hass.config_entries.flow, "async_init", recorded):
        yield started


def _adapter(address_network: IPv4Network, *, enabled: bool = True) -> dict[str, Any]:
    """Return the adapter the network integration reports on a network."""
    return {
        "name": "eth0",
        "index": 0,
        "enabled": enabled,
        "auto": True,
        "default": True,
        "ipv4": [
            {
                "address": str(address_network[5]),
                "network_prefix": address_network.prefixlen,
            }
        ],
        "ipv6": [],
    }


def _listed_mac(fake: FakeDevice, device_id: str) -> str:
    """Return the MAC address a hub lists a camera with, as an entry keeps it."""
    return next(
        mac_identifier(entry["mac"])
        for entry in lensed_entries(fake)
        if entry["device_id"] == device_id
    )


def _camera(
    fake: FakeDevice,
    device_id: str,
    host: str,
    *,
    network_of: IPv4Network | None = HUB_NETWORK,
    ports: tuple[int, ...] = DISCOVERY_PORTS[:1],
    by_id: bool = False,
    **members: object,
) -> DiscoveryNeighbour:
    """Return a camera a hub lists, answering as it does when reached directly.

    It announces the model the hub lists with a region, and the MAC address
    the hub lists it with, or another one when it is matched by its
    identifier. It answers on the first port alone, as a camera that never
    sleeps does. A member given replaces the one it announces, and one given
    as None is left out.
    """
    info = identity(own_device(fake, device_id, by_id=by_id))
    return DiscoveryNeighbour(
        host=host,
        network=network_of,
        ports=ports,
        description={
            key: value
            for key, value in (
                CAMERA
                | {
                    "device_model": f"{info['device_model']}(EU)",
                    "mac": info["mac"],
                    "ip": host,
                }
                | members
            ).items()
            if value is not None
        },
    )


def _other(kind: str, document: JsonObject) -> DiscoveryNeighbour:
    """Return a device of another family around the hub, as it answers a search."""
    return DiscoveryNeighbour(
        host=(host := OTHER_HOSTS[kind]),
        network=HUB_NETWORK,
        description=document | {"mac": OTHER_MACS[kind], "ip": host},
    )


def _relist(
    fake: FakeDevice, edit: Callable[[list[JsonObject]], list[JsonObject]]
) -> None:
    """Edit the list of the cameras the hub lists apart from its child list."""
    fake.set(
        catalog.GENERAL_CAMERAS.method,
        catalog.nest(
            *catalog.GENERAL_LIST_PATH,
            value=edit([*general_entries(fake.responses)]),
        ),
    )


def _with_shed(entries: list[JsonObject]) -> list[JsonObject]:
    """Return the list of the cameras listed apart with a third one."""
    return [*entries, entries[0] | SHED_ENTRY]


def _without(device_id: str) -> Callable[[list[JsonObject]], list[JsonObject]]:
    """Return the edit of the list of the cameras listed apart that leaves one out."""
    return lambda entries: [
        entry for entry in entries if entry["device_id"] != device_id
    ]


def _changed(
    device_id: str, **changes: object
) -> Callable[[list[JsonObject]], list[JsonObject]]:
    """Return the edit that changes members of one camera, those set to None removed."""
    return lambda entries: [
        {
            key: value
            for key, value in (
                entry | changes if entry["device_id"] == device_id else entry
            ).items()
            if value is not None
        }
        for entry in entries
    ]


def _shed(**members: object) -> DiscoveryNeighbour:
    """Return the third camera the hub may list, as it answers a search."""
    return DiscoveryNeighbour(
        host=SHED_HOST,
        network=HUB_NETWORK,
        description=CAMERA
        | {"device_model": "C260(EU)", "mac": SHED_ENTRY["mac"], "ip": SHED_HOST}
        | members,
    )


def _ignored(hass: HomeAssistant, mac: str) -> MockConfigEntry:
    """Add the entry of an ignored offer of a device; return it."""
    entry = MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id=mac, title="Ignored"
    )
    entry.add_to_hass(hass)
    return entry


def _search_of(entry: MockConfigEntry) -> TapoKasaCameraSearch:
    """Return the search the runtime data of a hub entry holds."""
    assert isinstance(search := entry.runtime_data.search, TapoKasaCameraSearch)
    return search


async def _async_set_up(
    hass: HomeAssistant, entry: MockConfigEntry
) -> TapoKasaCameraSearch:
    """Set up the hub entry, let its first search end and return its search."""
    await setup_integration(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    return _search_of(entry)


def _broadcast_ports(discovery: DiscoveryWire) -> list[int]:
    """Return the port of the broadcast of each search, in order."""
    return [sent.port for sent in discovery.searches if sent.host == LIMITED_BROADCAST]


def _sweep_ports(discovery: DiscoveryWire) -> list[int]:
    """Return the port of each sweep, in order, read from its first host."""
    return [sent.port for sent in discovery.searches if sent.host == SWEPT_HOSTS[0]]


def _offers(
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
) -> dict[str, tuple[str, dict[str, str]]]:
    """Return the step and the placeholders each offer was shown with, by MAC address."""
    return {
        data[CONF_MAC]: (result["step_id"], result["description_placeholders"])
        for data, result in started
        if result["type"] is FlowResultType.FORM
    }


def _open(hass: HomeAssistant) -> dict[str, str]:
    """Return the source of each flow of the integration in progress, by unique id."""
    return {
        flow["context"]["unique_id"]: flow["context"]["source"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    }


def _search_logs(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """Return the level and the message of each record of the search."""
    return [
        (record.levelno, record.getMessage())
        for record in logged(caplog)
        if record.name == LOGGER
    ]


def _offer_log(name: str) -> tuple[int, str]:
    """Return the record of the offer of a camera the hub lists."""
    return (
        logging.DEBUG,
        f"Offering to set up {name}, which {HUB_TITLE} lists, on its own",
    )


async def _async_hub_diagnostics(
    hass: HomeAssistant, entry: MockConfigEntry
) -> dict[str, Any]:
    """Return the diagnostics of the hub of an entry, its lists and its search."""
    (hub,) = [
        device["hub"]
        for device in (await async_get_config_entry_diagnostics(hass, entry))["devices"]
        if device["hub"] is not None
    ]
    return hub


def _unreachable(aioclient_mock: AiohttpClientMocker, host: str) -> None:
    """Make every connection to a host over HTTP fail."""
    aioclient_mock.post(
        re.compile(rf"^https?://{re.escape(host)}(?:[:/]|$)"),
        exc=ClientConnectionError(),
    )


async def _async_confirm(
    hass: HomeAssistant, flow_id: str, *steps: str
) -> ConfigFlowResult:
    """Confirm an offer and log in to the camera with an account and a camera account.

    The steps the flow shows after the confirmation are checked against
    the steps given, and the entry is created at the end.
    """
    with patch(
        f"custom_components.{DOMAIN}.config_flow.async_check_stream_client_error"
    ):
        result = await hass.config_entries.flow.async_configure(flow_id, {})
        answers = {
            "cloud_password": {CONF_PASSWORD: PASSWORD},
            "hub_confirm": {},
            "stream": STREAM_ACCOUNT,
        }
        for step in steps:
            assert result["step_id"] == step
            result = await hass.config_entries.flow.async_configure(
                flow_id, answers[step]
            )
        await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    return result


def _flow_id(hass: HomeAssistant, mac: str) -> str:
    """Return the id of the flow in progress of a device."""
    (flow_id,) = [
        flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["unique_id"] == mac
    ]
    return flow_id


@given(st.text())
def test_short_model_is_its_leading_letters_and_digits(model: str) -> None:
    """Test that the compared part of a model is the start of it, upper-cased.

    It ends at the first character that is neither an ASCII capital letter
    nor a digit once upper-cased.
    """
    short = discovery_module._short_model(model)

    assert (upper := model.upper()).startswith(short)
    assert re.fullmatch("[0-9A-Z]*", short)
    assert len(short) == len(upper) or not re.match("[0-9A-Z]", upper[len(short)])


@given(
    st.from_regex("[0-9A-Za-z]{1,12}", fullmatch=True),
    st.from_regex(r"\(?[A-Za-z]{0,3}\)?|/[0-9.]{0,4}", fullmatch=True),
)
def test_short_model_drops_the_region(model: str, region: str) -> None:
    """Test that a model compares the same with any region or version it names."""
    assert discovery_module._short_model(f"{model}({region}") == model.upper()
    assert discovery_module._short_model(f"{model} {region}") == model.upper()


def test_short_model_of_no_model() -> None:
    """Test that no model compares as an empty one."""
    assert discovery_module._short_model(None) == ""


async def test_cameras_offered_at_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test that the cameras a hub lists apart are offered at the setup of the hub.

    One search runs at once, a broadcast on the port most devices answer
    on, and each camera that answers is offered under the name it has, with
    the name of its hub. The timer of the searches runs, and its first tick
    finds no camera left to look for: it stops without a search. Everything
    is logged at debug level, without any address.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    porch_mac = _listed_mac(fake_device, PORCH_APART)
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]

    search = await _async_set_up(hass, mock_config_entry)

    assert [(sent.host, sent.port) for sent in discovery.searches] == [
        (LIMITED_BROADCAST, DISCOVERY_PORTS[0])
    ]
    assert discovery.pauses == [WINDOW]
    assert {data[CONF_MAC]: data for data, _ in started} == {
        garden_mac: {
            CONF_HOST: GARDEN_HOST,
            CONF_MAC: garden_mac,
            CONF_NAME: "Garden camera",
        },
        porch_mac: {
            CONF_HOST: PORCH_HOST,
            CONF_MAC: porch_mac,
            CONF_NAME: "Porch camera",
        },
    }
    assert _offers(started) == {
        garden_mac: (
            "discovery_confirm_hub",
            {"name": "Garden camera", "host": GARDEN_HOST, "hub": HUB_TITLE},
        ),
        porch_mac: (
            "discovery_confirm_hub",
            {"name": "Porch camera", "host": PORCH_HOST, "hub": HUB_TITLE},
        ),
    }
    assert _open(hass) == dict.fromkeys(
        (garden_mac, porch_mac), SOURCE_INTEGRATION_DISCOVERY
    )
    assert (search.found, search.others, search.swept) == (2, 0, False)
    assert search.last_search == dt_util.utcnow()
    assert search.offered == {garden_mac, porch_mac}
    assert search._cancel_timer is not None
    assert {_offer_log("Garden camera"), _offer_log("Porch camera")} <= set(
        _search_logs(caplog)
    )
    assert all(level == logging.DEBUG for level, _ in _search_logs(caplog))

    await advance(hass, freezer, SEARCH_INTERVAL)

    assert len(discovery.search_endpoints) == 1
    assert search.waiting == 0
    assert search._cancel_timer is None
    assert all(endpoint.closed for endpoint in discovery.search_endpoints)


async def test_silent_camera_searched_every_quarter(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test that a camera that stays silent is searched for every 15 minutes.

    Each search broadcasts on the other port than the one before, and the
    camera already offered is neither searched for nor offered again: its
    answers are dropped. The diagnostics tell the camera the search waits
    for, and the one it offered.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))

    search = await _async_set_up(hass, mock_config_entry)
    for _ in range(3):
        await advance(hass, freezer, SEARCH_INTERVAL)

    assert _broadcast_ports(discovery) == [*DISCOVERY_PORTS, *DISCOVERY_PORTS]
    assert len(discovery.searches) == 4
    assert [data[CONF_MAC] for data, _ in started] == [garden_mac]
    assert (search.waiting, search.found, search.swept) == (1, 1, False)
    assert search._cancel_timer is not None
    diagnostics = await _async_hub_diagnostics(hass, mock_config_entry)
    assert diagnostics["camera_search"] == {
        "waiting": 1,
        "found": 1,
        "others": 0,
        "last_search": dt_util.utcnow().isoformat(),
        "swept": False,
    }
    assert [paired["found_on_network"] for paired in diagnostics["paired"]] == [
        True,
        False,
    ]
    assert NOTHING_TO_OFFER in (records := _search_logs(caplog))
    assert MISMATCH not in records
    assert (
        logging.DEBUG,
        f"Searching the network for 1 cameras {HUB_TITLE} lists",
    ) in records


async def test_offer_confirmed_then_entry_removed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    wires: list[object],
    log_hunt: None,
) -> None:
    """Test a camera offered, set up on its own, then removed again.

    The entry is created at the address the camera answered from, and the
    camera leaves the search as soon as the entry is added, which stops the
    timer once no camera is left. Once the entry is removed, the camera is a
    gain again: it is searched for at once and offered again, and the new
    offer sets it up again.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]
    wires.append(
        wire_of(
            aioclient_mock,
            own_device(fake_device, GARDEN_APART, by_id=False),
            TapoKasaEncryption.PASSTHROUGH,
            GARDEN_HOST,
        )
    )
    search = await _async_set_up(hass, mock_config_entry)

    result = await _async_confirm(
        hass, _flow_id(hass, garden_mac), "cloud_password", "stream"
    )

    entry = result["result"]
    assert entry.unique_id == garden_mac
    assert entry.data[CONF_HOST] == GARDEN_HOST
    assert entry.state is ConfigEntryState.LOADED
    assert search.waiting == 0
    assert search.offered == {_listed_mac(fake_device, PORCH_APART)}
    assert search._cancel_timer is None
    assert len(discovery.search_endpoints) == 1

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(discovery.search_endpoints) == 2
    assert search.found == 3
    assert [data[CONF_MAC] for data, _ in started].count(garden_mac) == 2
    assert _open(hass).keys() == {garden_mac, _listed_mac(fake_device, PORCH_APART)}

    result = await _async_confirm(
        hass, _flow_id(hass, garden_mac), "cloud_password", "stream"
    )

    assert result["result"].state is ConfigEntryState.LOADED
    assert search._cancel_timer is None


@pytest.mark.parametrize(
    ("adapter_network", "sweeps"),
    [
        pytest.param(HUB_NETWORK, [], id="broadcast"),
        pytest.param(None, [DISCOVERY_PORTS[0]] * 2, id="swept"),
    ],
)
async def test_ignored_offer_offered_again_once_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    sweeps: list[int],
    log_hunt: None,
) -> None:
    """Test that an ignored offer is not made again until its ignored entry is removed.

    The camera leaves the search as the user ignores it, and the timer stops
    once no camera is left. Once the ignored entry is removed, the camera is
    a gain: it is searched for at once, on the port most devices answer on,
    with a sweep of the network of the hub when the hub is outside the
    networks of Home Assistant and no sweep started in the last 15 minutes,
    and offered again.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]
    search = await _async_set_up(hass, mock_config_entry)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IGNORE},
        data={"unique_id": garden_mac, "title": "Garden camera"},
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    ignored = result["result"]
    assert _open(hass) == {
        _listed_mac(fake_device, PORCH_APART): SOURCE_INTEGRATION_DISCOVERY
    }
    assert search.offered == {_listed_mac(fake_device, PORCH_APART)}
    assert search._cancel_timer is None

    await advance(hass, freezer, SEARCH_INTERVAL)
    assert len(discovery.search_endpoints) == 1

    await hass.config_entries.async_remove(ignored.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _broadcast_ports(discovery) == [DISCOVERY_PORTS[0]] * 2
    assert _sweep_ports(discovery) == sweeps
    assert search.found == 3
    assert garden_mac in _open(hass)
    assert search._cancel_timer is not None


@pytest.mark.parametrize(
    ("adapter_network", "delay", "swept"),
    [
        pytest.param(HUB_NETWORK, REFRESH, False, id="broadcast"),
        pytest.param(None, SEARCH_INTERVAL + REFRESH, True, id="swept"),
    ],
)
async def test_camera_listed_later_searched_at_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    delay: timedelta,
    swept: bool,
    log_hunt: None,
) -> None:
    """Test that a camera the hub lists once set up is searched for at once.

    The refresh of the hub that lists it starts a search on the port most
    devices answer on, the only one the camera answers on, which sweeps the
    network of the hub when it applies, since no sweep started in the last
    15 minutes, and offers the camera.
    """
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]
    search = await _async_set_up(hass, mock_config_entry)
    freezer.tick(delay - REFRESH)
    searches = len(discovery.search_endpoints)
    _relist(fake_device, _with_shed)
    discovery.neighbours.append(_shed())

    await advance(hass, freezer, REFRESH)

    assert len(discovery.search_endpoints) == searches + 1
    assert search.swept is swept
    assert _offers(started)[mac_identifier(SHED_ENTRY["mac"])] == (
        "discovery_confirm_hub",
        {"name": "Shed camera", "host": SHED_HOST, "hub": HUB_TITLE},
    )
    assert search.found == 3


@pytest.mark.parametrize("adapter_network", [None])
async def test_hub_outside_the_networks_swept(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test the sweep of the network of a hub no network of Home Assistant holds.

    The search of the setup sweeps the 253 other hosts of the /24 network
    of the hub after its broadcast, one datagram every 50 ms, which finds a
    camera no broadcast reaches. A camera that becomes listed just after is
    searched for at once, without a sweep since one started in the last 15
    minutes, and the next search sweeps for it. The searches every 15
    minutes then broadcast alone, until 6 hours passed since the latest
    sweep: the next one sweeps again. The broadcasts alternate their port
    from one search to the next, and the sweeps from one sweep to the next,
    both from the port most devices answer on.
    """
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))

    search = await _async_set_up(hass, mock_config_entry)

    assert [(sent.host, sent.port) for sent in discovery.searches] == [
        (LIMITED_BROADCAST, DISCOVERY_PORTS[0]),
        *((host, DISCOVERY_PORTS[0]) for host in SWEPT_HOSTS),
    ]
    assert discovery.pauses == [SPACING] * len(SWEPT_HOSTS) + [WINDOW]
    assert search.swept
    assert (await _async_hub_diagnostics(hass, mock_config_entry))["camera_search"][
        "swept"
    ]
    assert [data[CONF_MAC] for data, _ in started] == [
        _listed_mac(fake_device, GARDEN_APART)
    ]

    _relist(fake_device, _with_shed)
    await advance(hass, freezer, REFRESH)
    assert len(discovery.search_endpoints) == 2
    assert not search.swept

    sweeps = [DISCOVERY_PORTS[0]]
    for port in (*DISCOVERY_PORTS, DISCOVERY_PORTS[0]):
        await advance(hass, freezer, SEARCH_INTERVAL)
        assert search.swept
        assert _sweep_ports(discovery) == [*sweeps, port]
        sweeps.append(port)
        for _ in range(SWEEP_INTERVAL // SEARCH_INTERVAL - 1):
            await advance(hass, freezer, SEARCH_INTERVAL)
            assert not search.swept
    assert _sweep_ports(discovery) == sweeps
    assert _broadcast_ports(discovery) == [
        DISCOVERY_PORTS[0],
        *(
            DISCOVERY_PORTS[turn % 2]
            for turn in range(len(discovery.search_endpoints) - 1)
        ),
    ]
    assert all(level == logging.DEBUG for level, _ in _search_logs(caplog))


@pytest.mark.parametrize("adapter_network", [None])
async def test_disabled_adapter_leaves_the_hub_swept(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    discovery: DiscoveryWire,
) -> None:
    """Test that the network of a disabled adapter does not hold the hub."""
    with patch.object(
        network,
        "async_get_adapters",
        AsyncMock(
            return_value=[
                _adapter(IPv4Network("10.10.10.0/24")),
                _adapter(HUB_NETWORK, enabled=False),
            ]
        ),
    ):
        search = await _async_set_up(hass, mock_config_entry)

    assert search.swept
    assert _sweep_ports(discovery) == [DISCOVERY_PORTS[0]]


@pytest.mark.parametrize(
    "order", ["dhcp_after", "dhcp_before", "dhcp_during", "dhcp_initializing"]
)
async def test_dhcp_discovery_of_a_camera_meets_its_offer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    order: str,
    log_hunt: None,
) -> None:
    """Test that a camera DHCP discovery finds as well is offered once.

    A DHCP flow after the offer aborts, as another flow sets the camera up.
    A DHCP flow in progress, from before the setup of the hub, still
    identifying the camera then, or started during its search, keeps the
    camera out of the search: the search offers the other camera alone. The
    one offer names the hub and the camera each time it is opened, whichever
    discovery made it and even when the hub was set up afterwards.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]
    dhcp: list[ConfigFlowResult] = []

    async def async_dhcp() -> None:
        """Start the DHCP flow of the camera."""
        dhcp.append(
            await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_DHCP},
                data=DhcpServiceInfo(
                    ip=GARDEN_HOST,
                    hostname="c260_00c260",
                    macaddress=garden_mac.replace(":", ""),
                ),
            )
        )

    pause = probe._async_pause

    async def pause_with_dhcp(delay: float) -> None:
        """Wait as the search does, DHCP discovering the camera while answers come."""
        await pause(delay)
        if delay == WINDOW and not dhcp:
            await async_dhcp()

    identifying, release = asyncio.Event(), asyncio.Event()
    discover = probe._async_discover

    async def held_discover(host: str) -> JsonObject | None:
        """Probe a host as an identification does, the garden camera once released."""
        if host == GARDEN_HOST:
            identifying.set()
            await release.wait()
        return await discover(host)

    if order == "dhcp_before":
        await async_dhcp()
    with (
        patch.object(
            probe, "_async_pause", pause_with_dhcp if order == "dhcp_during" else pause
        ),
        patch.object(
            probe,
            "_async_discover",
            held_discover if order == "dhcp_initializing" else discover,
        ),
    ):
        if order == "dhcp_initializing":
            # A task Home Assistant does not track, which nothing waits for.
            initializing = asyncio.create_task(async_dhcp())
            await identifying.wait()
        search = await _async_set_up(hass, mock_config_entry)
        if order == "dhcp_initializing":
            release.set()
            await initializing
    if order == "dhcp_after":
        await async_dhcp()

    # The interface asks for the step of an offer again each time it is opened.
    opened = await hass.config_entries.flow.async_configure(_flow_id(hass, garden_mac))
    assert (opened["step_id"], opened["description_placeholders"]) == (
        "discovery_confirm_hub",
        {"name": "Garden camera", "host": GARDEN_HOST, "hub": HUB_TITLE},
    )
    (result,) = dhcp
    if order == "dhcp_after":
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_in_progress"
        assert _open(hass)[garden_mac] == SOURCE_INTEGRATION_DISCOVERY
        assert search.found == 2
    else:
        assert result["type"] is FlowResultType.FORM
        assert _open(hass)[garden_mac] == SOURCE_DHCP
        assert [data[CONF_MAC] for data, _ in started] == [
            _listed_mac(fake_device, PORCH_APART)
        ]
        assert search.found == 1
    assert len(_open(hass)) == 2


async def test_entry_in_setup_retry_follows_its_camera(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    caplog: pytest.LogCaptureFixture,
    secret_hunt: None,
) -> None:
    """Test that the entry of a camera in setup retry gets the address the camera answers from.

    The entry fails into setup retry at its former address, which makes the
    camera a gain. The flow the answer starts updates the address of the
    entry and aborts, the entry reloads and connects, and nothing is
    offered or counted.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, GARDEN_APART, reachable=False, by_id=False
    )
    wire_of(aioclient_mock, own.device, TapoKasaEncryption.PASSTHROUGH, GARDEN_HOST)
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))

    search = await _async_set_up(hass, mock_config_entry)

    assert own.entry.data[CONF_HOST] == GARDEN_HOST
    assert own.entry.state is ConfigEntryState.LOADED
    assert [(data, result["type"], result["reason"]) for data, result in started] == [
        (
            {CONF_HOST: GARDEN_HOST, CONF_MAC: garden_mac},
            FlowResultType.ABORT,
            "already_configured",
        )
    ]
    assert (search.found, search.others, search.offered) == (0, 0, set())
    assert (
        logging.DEBUG,
        f"Giving {own.entry.title} the address it answered from",
    ) in _search_logs(caplog)
    assert not [
        warning for warning in unexpected_warnings(caplog) if warning.startswith(LOGGER)
    ]


async def test_answer_that_names_another_camera(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test an answer with the MAC address of a camera from the address of another.

    An answer is not authenticated: the entry in setup retry follows it, and
    does not take the camera that logs it in for its own. It stays in setup
    retry, so that it still follows its own camera once that one answers.
    """
    porch, garden = [
        await async_add_own_entry(
            hass,
            aioclient_mock,
            fake_device,
            device_id,
            reachable=device_id == PORCH_APART,
        )
        for device_id in (PORCH_APART, GARDEN_APART)
    ]
    host, forged = garden.entry.data[CONF_HOST], porch.entry.data[CONF_HOST]
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, forged, by_id=True))

    await _async_set_up(hass, mock_config_entry)

    assert porch.entry.state is ConfigEntryState.LOADED
    assert garden.entry.data[CONF_HOST] == forged
    assert garden.entry.state is ConfigEntryState.SETUP_RETRY
    assert garden.entry.error_reason_translation_key == "unexpected_device"

    garden.reach(True)
    discovery.neighbours[:] = [
        _camera(fake_device, GARDEN_APART, host, ports=DISCOVERY_PORTS, by_id=True)
    ]
    await advance(hass, freezer, SEARCH_INTERVAL)

    assert garden.entry.data[CONF_HOST] == host
    assert garden.entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("adapter_network", [HUB_NETWORK, None])
async def test_entry_failing_later_follows_its_camera(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    adapter_network: IPv4Network | None,
) -> None:
    """Test that the entry of a camera that fails long after the setup of the hub gets its address at once.

    The camera answers on the port most devices answer on alone, which the
    search its entry starts as it fails uses, whatever port the earlier
    searches used, its sweep included when the hub is outside the networks
    of Home Assistant.
    """
    await _async_set_up(hass, mock_config_entry)
    await advance(hass, freezer, SEARCH_INTERVAL)
    searches = len(discovery.search_endpoints)
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, GARDEN_APART, reachable=False, by_id=False
    )
    wire_of(aioclient_mock, own.device, TapoKasaEncryption.PASSTHROUGH, GARDEN_HOST)
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))

    await hass.config_entries.async_setup(own.entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(discovery.search_endpoints) == searches + 1
    assert own.entry.data[CONF_HOST] == GARDEN_HOST
    assert own.entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("back", [False, True], ids=["moved", "back"])
async def test_answer_during_an_attempt_of_an_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    back: bool,
) -> None:
    """Test an answer that comes during an attempt of an entry in setup retry.

    The flow it starts lets the attempt end. An attempt that fails at the
    former address of the camera leaves the entry to the address the camera
    answered from, at which it is set up at once. One that connects shows
    that the camera is where the entry looks for it: the entry keeps its
    address, whichever host answered in the name of the camera.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    (held := asyncio.Event()).set()
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        fake_device,
        GARDEN_APART,
        reachable=False,
        by_id=False,
        held=held,
    )
    former = own.entry.data[CONF_HOST]
    search = await _async_set_up(hass, mock_config_entry)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    wire_of(aioclient_mock, own.device, TapoKasaEncryption.PASSTHROUGH, GARDEN_HOST)
    discovery.neighbours.append(
        _camera(fake_device, GARDEN_APART, GARDEN_HOST, ports=DISCOVERY_PORTS)
    )

    held.clear()
    own.reach(back)
    freezer.tick(ATTEMPT)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    freezer.tick(SEARCH_INTERVAL)
    async_fire_time_changed(hass)
    assert (running := search._running) is not None
    await running
    await hass.async_block_till_done()

    assert own.entry.state is ConfigEntryState.SETUP_IN_PROGRESS
    assert own.entry.data[CONF_HOST] == former
    assert started == []

    held.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert own.entry.data[CONF_HOST] == (former if back else GARDEN_HOST)
    assert own.entry.state is ConfigEntryState.LOADED
    assert [(data, result["reason"]) for data, result in started] == [
        ({CONF_HOST: GARDEN_HOST, CONF_MAC: garden_mac}, "already_configured")
    ]


async def test_answer_kept_until_the_start_leaves_an_entry_set_up_meanwhile(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
) -> None:
    """Test an entry set up between an answer to the search and the flow it starts.

    Home Assistant keeps the flows of the discoveries until it has started.
    A camera slower to start than Home Assistant leaves its entry in setup
    retry, for which another host answers the search; by the time the flow
    runs, the camera is reached at its address, which its entry keeps, and
    nothing is sent to that host.
    """
    hass.set_state(CoreState.starting)
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, GARDEN_APART, reachable=False, by_id=False
    )
    former = own.entry.data[CONF_HOST]
    wire_of(aioclient_mock, own.device, TapoKasaEncryption.PASSTHROUGH, FORGER_HOST)
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, FORGER_HOST))
    await _async_set_up(hass, mock_config_entry)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert started == []

    own.reach(True)
    assert await hass.config_entries.async_reload(own.entry.entry_id)
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [result["reason"] for _, result in started] == ["already_configured"]
    assert own.entry.data[CONF_HOST] == former
    assert own.entry.state is ConfigEntryState.LOADED
    assert FORGER_HOST not in {call[1].host for call in aioclient_mock.mock_calls}


async def test_camera_added_while_its_offer_identifies_a_host(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
) -> None:
    """Test a camera added by hand while the flow of its offer identifies a host.

    The flow ends once the host is identified, without a change of the
    address the camera was added at.
    """
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, FORGER_HOST))
    identifying, release = asyncio.Event(), asyncio.Event()
    discover = probe._async_discover

    async def held_discover(host: str) -> JsonObject | None:
        """Probe a host as an identification does, once released."""
        identifying.set()
        await release.wait()
        return await discover(host)

    with patch.object(probe, "_async_discover", held_discover):
        await setup_integration(hass, mock_config_entry)
        await identifying.wait()
        own = await async_add_own_entry(
            hass, aioclient_mock, fake_device, GARDEN_APART, reachable=True, by_id=False
        )
        added = own.entry.data[CONF_HOST]
        assert await hass.config_entries.async_setup(own.entry.entry_id)
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert [result["reason"] for _, result in started] == ["already_configured"]
    assert own.entry.data[CONF_HOST] == added
    assert own.entry.state is ConfigEntryState.LOADED


async def test_entry_under_a_host_name_left_to_its_name(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the entry of a camera in setup retry that is stored under a host name.

    The name follows the camera by itself, so that the address the camera
    answers from never takes its place, and the camera is not searched for:
    the timer stops once the other camera is offered.
    """
    host = "garden-camera.example"
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, GARDEN_APART, reachable=False, by_id=False
    )
    hass.config_entries.async_update_entry(
        own.entry, data={**own.entry.data, CONF_HOST: host}
    )
    _unreachable(aioclient_mock, host)
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]

    search = await _async_set_up(hass, mock_config_entry)

    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert [data[CONF_MAC] for data, _ in started] == [
        _listed_mac(fake_device, PORCH_APART)
    ]
    assert own.entry.data[CONF_HOST] == host
    assert NOTHING_TO_OFFER in _search_logs(caplog)

    await advance(hass, freezer, SEARCH_INTERVAL)

    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert search.waiting == 0
    assert search._cancel_timer is None
    assert len(discovery.search_endpoints) == 1


@pytest.mark.parametrize("adapter_network", [None])
async def test_sweeps_rest_between_gains(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test that gains in a row never sweep the network of the hub twice in 15 minutes.

    A gain 20 minutes after a sweep sweeps at once. A gain a tick sees 10
    minutes later is searched for by broadcast alone, and the next tick
    sweeps for it. Each of these sweeps goes to the port most devices answer
    on.
    """
    ignored = [
        _ignored(hass, _listed_mac(fake_device, device_id))
        for device_id in (GARDEN_APART, PORCH_APART)
    ]
    _relist(fake_device, _with_shed)
    search = await _async_set_up(hass, mock_config_entry)
    await advance(hass, freezer, SEARCH_INTERVAL)
    assert _sweep_ports(discovery) == [DISCOVERY_PORTS[0]]

    freezer.tick(SEARCH_INTERVAL / 3)
    await hass.config_entries.async_remove(ignored.pop().entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _sweep_ports(discovery) == [DISCOVERY_PORTS[0]] * 2

    with patch.object(search, "async_follow"):
        await hass.config_entries.async_remove(ignored.pop().entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    searches = len(discovery.search_endpoints)
    await advance(hass, freezer, 2 * SEARCH_INTERVAL / 3)
    assert len(discovery.search_endpoints) == searches + 1
    assert _sweep_ports(discovery) == [DISCOVERY_PORTS[0]] * 2

    await advance(hass, freezer, SEARCH_INTERVAL)
    assert _sweep_ports(discovery) == [DISCOVERY_PORTS[0]] * 3


@pytest.mark.parametrize("adapter_network", [None])
@pytest.mark.parametrize(
    ("refused", "broadcasts"),
    [
        pytest.param(
            (LIMITED_BROADCAST, *SWEPT_HOSTS), [DISCOVERY_PORTS[0]] * 2, id="network"
        ),
        pytest.param(SWEPT_HOSTS, list(DISCOVERY_PORTS), id="hosts"),
    ],
)
async def test_failed_sweep_done_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    refused: tuple[str, ...],
    broadcasts: list[int],
) -> None:
    """Test that a sweep none of whose datagrams could be sent is done again by the next search.

    It takes no turn and counts as no sweep, which the diagnostics tell,
    whether or not the broadcast of the search was sent.
    """
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))
    discovery.search_errors.update(
        dict.fromkeys(refused, OSError("Network is unreachable"))
    )

    search = await _async_set_up(hass, mock_config_entry)

    assert not search.swept
    assert started == []

    discovery.search_errors.clear()
    await advance(hass, freezer, SEARCH_INTERVAL)

    assert search.swept
    assert _sweep_ports(discovery) == [DISCOVERY_PORTS[0]] * 2
    assert _broadcast_ports(discovery) == broadcasts
    assert [data[CONF_MAC] for data, _ in started] == [
        _listed_mac(fake_device, GARDEN_APART)
    ]


@pytest.mark.parametrize("adapter_network", [None])
@pytest.mark.parametrize(
    ("gain", "rest"),
    [
        pytest.param(False, SWEEP_INTERVAL, id="periodic"),
        pytest.param(True, SEARCH_INTERVAL, id="after_a_gain"),
    ],
)
async def test_sweep_rests_from_the_start_of_the_last_one(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    gain: bool,
    rest: timedelta,
) -> None:
    """Test that the time a sweep takes does not put off the next one by a tick.

    The time between two sweeps counts from the start of the search of the
    first one, so that the tick due that long after it sweeps again.
    """
    ignored = _ignored(hass, _listed_mac(fake_device, GARDEN_APART))
    start, pause = dt_util.utcnow(), probe._async_pause

    async def slow_pause(delay: float) -> None:
        """Wait as the search does, the clock moving on by the length of a sweep."""
        await pause(delay)
        if delay == WINDOW:
            freezer.tick(len(SWEPT_HOSTS) * SPACING)

    with patch.object(probe, "_async_pause", slow_pause):
        await _async_set_up(hass, mock_config_entry)
    if gain:
        await hass.config_entries.async_remove(ignored.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(_sweep_ports(discovery)) == 1

    await advance(hass, freezer, start + rest - dt_util.utcnow())

    assert len(_sweep_ports(discovery)) == 2


@pytest.mark.parametrize(
    ("adapter_network", "refused"),
    [
        pytest.param(HUB_NETWORK, (LIMITED_BROADCAST,), id="broadcast"),
        pytest.param(None, SWEPT_HOSTS, id="sweep"),
    ],
)
async def test_gain_during_a_failed_search(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    adapter_network: IPv4Network | None,
    refused: tuple[str, ...],
) -> None:
    """Test that a search that fails gives no turn back over a gain made meanwhile.

    The search that fails, or whose sweep does, has the turn of the port a
    sleeping camera answers on. The gain starts the turns again, so that the
    search queued behind it asks the port most devices answer on, the only
    one the camera answers on, and offers the camera.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    ignored = _ignored(hass, garden_mac)
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))
    search = await _async_set_up(hass, mock_config_entry)
    if adapter_network is None:
        freezer.tick(SWEEP_INTERVAL - SEARCH_INTERVAL)
    ports = _broadcast_ports, _sweep_ports
    before = [len(sent(discovery)) for sent in ports]
    discovery.search_errors.update(
        dict.fromkeys(refused, OSError("Network is unreachable"))
    )
    listening, release = asyncio.Event(), asyncio.Event()
    pause = probe._async_pause

    async def held_pause(delay: float) -> None:
        """Wait as the search does, the one that fails until the release."""
        await pause(delay)
        if delay == WINDOW and len(discovery.search_endpoints) == 2:
            listening.set()
            await release.wait()

    with patch.object(probe, "_async_pause", held_pause):
        freezer.tick(SEARCH_INTERVAL)
        async_fire_time_changed(hass)
        await listening.wait()
        await hass.config_entries.async_remove(ignored.entry_id)
        await hass.async_block_till_done()
        assert search._queued is True
        discovery.search_errors.clear()
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        sent(discovery)[count:] for sent, count in zip(ports, before, strict=True)
    ] == [
        [DISCOVERY_PORTS[1], DISCOVERY_PORTS[0]],
        [] if adapter_network else [DISCOVERY_PORTS[1], DISCOVERY_PORTS[0]],
    ]
    assert [data[CONF_MAC] for data, _ in started] == [garden_mac]


async def test_unusable_broadcast_address_leaves_the_others(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test that a broadcast address that cannot be sent to leaves the answers to the others.

    Home Assistant without a default route cannot send to the limited
    broadcast address, while the directed one of its adapter reaches the
    camera, which is offered without any warning.
    """
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))
    discovery.search_errors[LIMITED_BROADCAST] = OSError("Network is unreachable")

    with patch.object(
        network,
        "async_get_ipv4_broadcast_addresses",
        AsyncMock(
            return_value={
                IPv4Address(LIMITED_BROADCAST),
                HUB_NETWORK.broadcast_address,
            }
        ),
    ):
        search = await _async_set_up(hass, mock_config_entry)

    assert search.found == 1
    assert _offers(started).keys() == {_listed_mac(fake_device, GARDEN_APART)}
    assert unexpected_warnings(caplog) == []


@pytest.mark.parametrize(
    ("adapter_network", "answering"),
    [
        pytest.param(HUB_NETWORK, False, id="silent"),
        pytest.param(HUB_NETWORK, True, id="answering_at_its_address"),
        pytest.param(None, False, id="swept"),
    ],
)
async def test_entry_in_setup_retry_through_its_attempts(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    adapter_network: IPv4Network | None,
    answering: bool,
    caplog: pytest.LogCaptureFixture,
    secret_hunt: None,
) -> None:
    """Test a camera whose entry stays in setup retry through its attempts.

    The camera leaves the search while the first setup of its entry runs,
    and comes back as a gain once the entry fails into setup retry, which
    starts a search. The attempts of the entry that follow, each one setting
    it up again and failing again, make no gain and start no search: the
    camera is searched for once per tick, and the network of a swept hub,
    swept by the tick that follows the gain, is not swept again before 6
    hours. A camera that answers from the address its entry already has is
    neither given it again nor offered.
    """
    search = await _async_set_up(hass, mock_config_entry)
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, GARDEN_APART, reachable=False, by_id=False
    )
    if answering:
        discovery.neighbours.append(
            _camera(fake_device, GARDEN_APART, own.entry.data[CONF_HOST])
        )
    states = entered_states(own.entry)

    await hass.config_entries.async_setup(own.entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert len(discovery.search_endpoints) == 2
    while states.count(ConfigEntryState.SETUP_RETRY) < 4:
        await advance(hass, freezer, ATTEMPT)
        assert len(discovery.search_endpoints) == 2
    assert (
        states
        == [
            ConfigEntryState.SETUP_IN_PROGRESS,
            ConfigEntryState.SETUP_RETRY,
        ]
        * 4
    )
    assert search.waiting == 2

    for searches in (3, 4):
        await advance(hass, freezer, SEARCH_INTERVAL)
        assert len(discovery.search_endpoints) == searches
        assert _sweep_ports(discovery) == (
            [] if adapter_network else [DISCOVERY_PORTS[0]] * 2
        )
    assert started == []
    assert search.found == 0
    assert (NOTHING_TO_OFFER in (records := _search_logs(caplog))) is answering
    assert MISMATCH not in records


@pytest.mark.parametrize(
    "adapter_network",
    [
        pytest.param(HUB_NETWORK, id="broadcast"),
        pytest.param(UPPER_HALF, id="swept"),
    ],
)
async def test_entry_moved_once_per_search(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    adapter_network: IPv4Network,
) -> None:
    """Test a host that answers each search from another address in the name of a camera.

    The entry of the camera, in setup retry, is given each address, where it
    fails again. The reload that follows makes no gain: the host gets one
    search per tick, however many addresses it has, and the network of a
    swept hub is not swept again before 6 hours.
    """
    search = await _async_set_up(hass, mock_config_entry)
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, GARDEN_APART, reachable=False, by_id=False
    )
    states = entered_states(own.entry)
    for host in FORGED_HOSTS:
        _unreachable(aioclient_mock, host)
    answers = iter(FORGED_HOSTS * 5)

    async def broadcast_addresses(hass: HomeAssistant) -> set[IPv4Address]:
        """Return the broadcast addresses of a search, answered from the next address."""
        discovery.neighbours[:] = [
            _camera(
                fake_device,
                GARDEN_APART,
                host,
                network_of=adapter_network,
                ports=DISCOVERY_PORTS,
            )
            for host in islice(answers, 1)
        ]
        return {IPv4Address(LIMITED_BROADCAST)}

    with patch.object(
        network, "async_get_ipv4_broadcast_addresses", broadcast_addresses
    ):
        await hass.config_entries.async_setup(own.entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        hosts = [own.entry.data[CONF_HOST]]
        assert len(discovery.search_endpoints) == 2
        for searches in (3, 4, 5):
            await advance(hass, freezer, SEARCH_INTERVAL)
            hosts.append(own.entry.data[CONF_HOST])
            assert len(discovery.search_endpoints) == searches

    assert hosts == [*FORGED_HOSTS] * 2
    assert states.count(ConfigEntryState.NOT_LOADED) == len(hosts)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert search.waiting == 2
    assert len(_sweep_ports(discovery)) == (0 if adapter_network == HUB_NETWORK else 2)


@pytest.mark.parametrize("change", ["connected", "disabled", "removed"])
async def test_entry_that_leaves_setup_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    change: str,
) -> None:
    """Test that a camera is searched for no longer than its entry stays in setup retry.

    Once the entry connects or is disabled, the camera leaves the search,
    whose timer stops. Once the entry is removed, the camera is one without
    entry, searched for at once.
    """
    _relist(fake_device, _without(PORCH_APART))
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, GARDEN_APART, reachable=False, by_id=False
    )
    search = await _async_set_up(hass, mock_config_entry)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert search.waiting == 1
    searches = len(discovery.search_endpoints)

    match change:
        case "connected":
            own.reach(True)
            await advance(hass, freezer, ATTEMPT)
            assert own.entry.state is ConfigEntryState.LOADED
        case "disabled":
            await hass.config_entries.async_set_disabled_by(
                own.entry.entry_id, ConfigEntryDisabler.USER
            )
        case _:
            await hass.config_entries.async_remove(own.entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    removed = change == "removed"
    assert search.waiting == removed
    assert (search._cancel_timer is not None) is removed
    assert len(discovery.search_endpoints) == searches + removed
    await advance(hass, freezer, SEARCH_INTERVAL)
    assert len(discovery.search_endpoints) == searches + 2 * removed


@pytest.mark.parametrize(
    "forgery",
    [
        pytest.param({"device_model": "C110(EU)"}, id="other_model"),
        pytest.param({"device_type": "SMART.TAPOCHIME"}, id="other_family"),
        pytest.param(None, id="two_hosts"),
    ],
)
async def test_answer_that_does_not_match_dropped(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    forgery: dict[str, str] | None,
    log_hunt: None,
) -> None:
    """Test that an answer under the address of a listed camera that does not match it is dropped.

    An answer of another model or of a family that is neither a camera nor a
    doorbell, and one the address answered from two hosts, offer neither the
    camera nor another device.
    """
    if forgery is None:
        discovery.neighbours += [
            _camera(fake_device, GARDEN_APART, GARDEN_HOST),
            _camera(fake_device, GARDEN_APART, FORGER_HOST),
        ]
    else:
        discovery.neighbours.append(
            _camera(fake_device, GARDEN_APART, GARDEN_HOST, **forgery)
        )

    search = await _async_set_up(hass, mock_config_entry)

    assert started == []
    assert (search.found, search.others, search.waiting) == (0, 0, 2)
    assert (MISMATCH in (records := _search_logs(caplog))) is (forgery is not None)
    assert NOTHING_TO_OFFER not in records


async def test_answer_of_a_device_of_the_child_list_dropped(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test that an answer under the address of a device of the child list is dropped.

    The battery camera the hub relays in its child list answers the search
    under the address the hub lists it with, as a camera no hub lists
    would: the hub already drives it, so that it is offered neither as a
    listed camera nor as another device.
    """
    fake_device.adopt(FakeDevice.load(HUB_FIXTURE))
    (relayed,) = [
        entry
        for entry in listed_entries(fake_device.responses, fake_device.dialect)
        if entry["device_id"] == HUB_CAMERA_ID
    ]
    discovery.neighbours.append(
        DiscoveryNeighbour(
            host=RELAYED_HOST,
            network=HUB_NETWORK,
            description=CAMERA
            | {
                "device_model": f"{relayed['device_model']}(EU)",
                "mac": relayed["mac"].replace(":", "-"),
                "ip": RELAYED_HOST,
            },
        )
    )

    search = await _async_set_up(hass, mock_config_entry)

    assert started == []
    assert (search.found, search.others) == (0, 0)
    assert NOTHING_TO_OFFER in (records := _search_logs(caplog))
    assert MISMATCH not in records


@pytest.mark.parametrize(
    ("listed", "announced"),
    [
        pytest.param("C260", None, id="no_model_announced"),
        pytest.param(None, "C110(EU)", id="no_model_listed"),
        pytest.param("c260", "C260(EU)", id="any_case"),
    ],
)
async def test_models_compared_only_when_both_are_known(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    listed: str | None,
    announced: str | None,
) -> None:
    """Test that a camera is matched by its address alone when either model is unknown.

    Both models are compared upper-cased, without their region.
    """
    discovery.neighbours.append(
        _camera(fake_device, GARDEN_APART, GARDEN_HOST, device_model=announced)
    )
    _relist(fake_device, _changed(GARDEN_APART, device_model=listed))

    search = await _async_set_up(hass, mock_config_entry)

    assert [data[CONF_MAC] for data, _ in started] == [
        _listed_mac(fake_device, GARDEN_APART)
    ]
    assert search.found == 1


async def test_malformed_answers_ignored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test that the datagrams that are no answer to keep are ignored.

    An oversized or malformed datagram, an answer without result, and an
    answer from an IPv6 or a loopback source offer nothing, and the
    camera that answers properly is offered.
    """
    camera = _camera(fake_device, GARDEN_APART, GARDEN_HOST)
    other = description("SMART.IPCAMERA", "C210", mac=OTHER_MACS["camera"])
    discovery.neighbours.append(
        DiscoveryNeighbour(
            host=camera.host,
            network=camera.network,
            description=camera.description,
            extra=(
                (GARDEN_HOST, b"\x02\x00"),
                (GARDEN_HOST, answer({"error_code": 0})),
                (
                    GARDEN_HOST,
                    answer({"error_code": 0, "result": other | {"pad": "x" * 5000}}),
                ),
                (GARDEN_HOST, b"\x02\x00\x00\x01" + b"{" * 40),
                ("2001:db8::61", answer({"error_code": 0, "result": other})),
                ("127.0.0.1", answer({"error_code": 0, "result": other})),
            ),
        )
    )

    search = await _async_set_up(hass, mock_config_entry)

    assert [data[CONF_MAC] for data, _ in started] == [
        _listed_mac(fake_device, GARDEN_APART)
    ]
    assert (search.found, search.others) == (1, 0)


async def test_offer_of_a_host_that_suspends_its_logins(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
) -> None:
    """Test that a host found by the search has its address in no warning.

    The host answers the search, stays silent when it is identified over
    UDP, and suspends its logins without telling for how long when it is
    identified over HTTP. Its flow ends before any form is shown, and the
    warning that tells the delay the client assumes does not tell which host
    it is about.
    """
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))
    aioclient_mock.post(
        re.compile(rf"^https?://{re.escape(GARDEN_HOST)}(?:[:/]|$)"),
        json={"error_code": -40404},
    )

    with patch.object(probe, "_async_discover", return_value=None):
        await _async_set_up(hass, mock_config_entry)

    assert [(data[CONF_HOST], result["reason"]) for data, result in started] == [
        (GARDEN_HOST, "account_locked")
    ]
    assert unexpected_warnings(caplog) == [
        f"{INTEGRATION_LOGGER}.client.transport: A device suspended its logins "
        "without telling for how long, no login is sent to it for 30 minutes"
    ]


@pytest.mark.parametrize("failure", ["open", "send"])
async def test_search_that_cannot_reach_the_network(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    failure: str,
    secret_hunt: None,
) -> None:
    """Test a search whose socket cannot be opened or written to.

    The search ends without any offer, and the next one tries again on the
    same port, the only one the camera answers on. The first failure is
    warned about once per setup of the hub entry, without any address, and
    the next ones are logged at debug level, as the cause of each one is.
    """
    message = f"Could not search the network for the cameras {HUB_TITLE} lists"
    error = OSError(101, "Network is unreachable")
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))
    if failure == "open":
        discovery.search_error = error
    else:
        discovery.search_errors[LIMITED_BROADCAST] = error

    search = await _async_set_up(hass, mock_config_entry)
    await advance(hass, freezer, SEARCH_INTERVAL)

    assert started == []
    assert search.last_search == dt_util.utcnow()
    assert search.waiting == 2
    assert [level for level, text in _search_logs(caplog) if text == message] == [
        logging.WARNING,
        logging.DEBUG,
    ]
    assert (
        _search_logs(caplog).count(
            (logging.DEBUG, f"The search was not sent: {error!r}")
        )
        == 2
    )
    assert unexpected_warnings(caplog) == [f"{LOGGER}: {message}"]

    discovery.search_error = None
    discovery.search_errors.clear()
    await advance(hass, freezer, SEARCH_INTERVAL)

    assert [data[CONF_MAC] for data, _ in started] == [
        _listed_mac(fake_device, GARDEN_APART)
    ]
    assert all(endpoint.closed for endpoint in discovery.search_endpoints)
    assert unexpected_warnings(caplog) == [f"{LOGGER}: {message}"]


@pytest.mark.parametrize("ending", ["unload", "stop"])
async def test_running_search_ends_with_the_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    ending: str,
    log_hunt: None,
) -> None:
    """Test that a running search ends at the unload of the hub entry or as Home Assistant stops.

    The search running is cancelled, whatever answered it, the one queued
    meanwhile never starts, and neither the timer nor a change of the
    entries starts any other. The search of an unloaded entry is forgotten.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    ignored = _ignored(hass, garden_mac)
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]
    listening, release = asyncio.Event(), asyncio.Event()
    pause = probe._async_pause

    async def held_pause(delay: float) -> None:
        """Wait as the search does, and for the release before the answers."""
        await pause(delay)
        if delay == WINDOW:
            listening.set()
            await release.wait()

    with patch.object(probe, "_async_pause", held_pause):
        await setup_integration(hass, mock_config_entry)
        # The first search of a run generates its key in the executor first.
        await listening.wait()
        search = _search_of(mock_config_entry)
        assert (running := search._running) is not None
        await hass.config_entries.async_remove(ignored.entry_id)
        await hass.async_block_till_done()
        assert search._queued is True

        if ending == "unload":
            assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        else:
            await hass.async_stop()
        await hass.async_block_till_done()
        release.set()
        await hass.async_block_till_done()

    assert running.cancelled()
    assert search._running is None
    assert len(discovery.search_endpoints) == 1
    assert all(endpoint.closed for endpoint in discovery.search_endpoints)
    assert started == []
    if ending == "unload":
        assert search._cancel_timer is None
        ignored = MockConfigEntry(
            domain=DOMAIN, source=SOURCE_IGNORE, unique_id=garden_mac, title="Garden"
        )
        await hass.config_entries.async_add(ignored)
        await hass.config_entries.async_remove(ignored.entry_id)
        await advance(hass, freezer, SEARCH_INTERVAL)
        assert len(discovery.search_endpoints) == 1
    else:
        await advance(hass, freezer, SEARCH_INTERVAL)
        assert len(discovery.search_endpoints) == 1


async def test_unload_without_running_search(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    discovery: DiscoveryWire,
) -> None:
    """Test the unload of a hub entry whose search is not running, its timer stopped."""
    search = await _async_set_up(hass, mock_config_entry)
    assert search._cancel_timer is not None

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert search._cancel_timer is None
    search.async_stop()
    assert search._cancel_timer is None


@pytest.mark.parametrize("at_a_tick", [False, True], ids=["followed", "at_a_tick"])
async def test_search_queued_during_a_search(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    at_a_tick: bool,
    log_hunt: None,
) -> None:
    """Test that one search runs at a time, a gain meanwhile queuing the next one.

    A tick while a search runs, with no gain, starts nothing. The queued
    search starts once the one running ends, and offers the camera that
    became a gain, whether the change of the entries or the next tick told
    it.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    ignored = _ignored(hass, garden_mac)
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]
    listening, release = asyncio.Event(), asyncio.Event()
    pause = probe._async_pause

    async def held_pause(delay: float) -> None:
        """Wait as the search does, the first one until the release."""
        await pause(delay)
        if delay == WINDOW and len(discovery.search_endpoints) == 1:
            listening.set()
            await release.wait()

    with patch.object(probe, "_async_pause", held_pause):
        await setup_integration(hass, mock_config_entry)
        # The first search of a run generates its key in the executor first.
        await listening.wait()
        search = _search_of(mock_config_entry)
        freezer.tick(SEARCH_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert len(discovery.search_endpoints) == 1
        assert search._queued is False
        with patch.object(
            search, "async_follow", wraps=None if at_a_tick else search.async_follow
        ):
            await hass.config_entries.async_remove(ignored.entry_id)
            await hass.async_block_till_done()
        if at_a_tick:
            assert search._queued is False
            freezer.tick(SEARCH_INTERVAL)
            async_fire_time_changed(hass)
        assert search._queued is True
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert len(discovery.search_endpoints) == 2
    assert search._queued is False
    assert _broadcast_ports(discovery) == [DISCOVERY_PORTS[0]] * 2
    assert sorted(data[CONF_MAC] for data, _ in started) == sorted(
        [_listed_mac(fake_device, PORCH_APART), garden_mac]
    )
    assert search.found == 2


async def test_camera_listed_during_a_search_searched_next(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
) -> None:
    """Test a camera the hub lists while a search waits for its answers.

    The device of the hub holds the new list before the refresh that read
    it ends and its listeners run, so that the look at the end of the search
    is the first to see the camera: it queues a search like any other gain,
    which finds the camera without waiting for a tick.
    """
    listening, release = asyncio.Event(), asyncio.Event()
    pause = probe._async_pause

    async def held_pause(delay: float) -> None:
        """Wait as the search does, the first one until the release."""
        await pause(delay)
        if delay == WINDOW and len(discovery.search_endpoints) == 1:
            listening.set()
            await release.wait()

    with patch.object(probe, "_async_pause", held_pause):
        await setup_integration(hass, mock_config_entry)
        await listening.wait()
        search = _search_of(mock_config_entry)
        _relist(fake_device, _with_shed)
        discovery.neighbours.append(_shed())
        await search.root.device.async_refresh()
        assert search._queued is False
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert _broadcast_ports(discovery) == [DISCOVERY_PORTS[0]] * 2
    assert _offers(started).keys() == {mac_identifier(SHED_ENTRY["mac"])}


async def test_gain_at_a_tick(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
) -> None:
    """Test that each tick looks at the cameras first, a gain then searched for.

    A camera whose entry went while nothing followed it is found by the
    tick, which searches for it.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    ignored = _ignored(hass, garden_mac)
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))
    search = await _async_set_up(hass, mock_config_entry)
    assert search.waiting == 1

    with patch.object(search, "async_follow"):
        await hass.config_entries.async_remove(ignored.entry_id)
        await hass.async_block_till_done()
    assert len(discovery.search_endpoints) == 1

    await advance(hass, freezer, SEARCH_INTERVAL)

    assert len(discovery.search_endpoints) == 2
    assert [data[CONF_MAC] for data, _ in started] == [garden_mac]


@pytest.mark.parametrize("by_id", [False, True], ids=["by_address", "by_id"])
async def test_entry_added_by_hand_leaves_the_search(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    wires: list[object],
    by_id: bool,
    log_hunt: None,
) -> None:
    """Test that a camera set up by hand leaves the search as its entry is added.

    The data of the hub do not change, so that only the change of the
    entries tells it: the timer stops once no camera is left, and no search
    runs any more. The camera set up by hand is on a network the broadcast
    does not reach, so that only the probe of its address finds it. The user
    asked for that camera, listed under its address or under its identifier:
    the flow asks for nothing about the hub.
    """
    porch = own_device(fake_device, PORCH_APART, by_id=by_id)
    wires.append(
        wire_of(aioclient_mock, porch, TapoKasaEncryption.PASSTHROUGH, PORCH_HOST)
    )
    discovery.neighbours.extend(
        (
            _camera(fake_device, GARDEN_APART, GARDEN_HOST),
            _camera(
                fake_device,
                PORCH_APART,
                PORCH_HOST,
                network_of=UPPER_HALF,
                by_id=by_id,
            ),
        )
    )
    search = await _async_set_up(hass, mock_config_entry)
    await advance(hass, freezer, SEARCH_INTERVAL)
    assert search.waiting == 1
    searches = len(discovery.search_endpoints)

    result = await _async_add_by_hand(hass, PORCH_HOST)

    assert result["result"].unique_id == mac_identifier(identity(porch)["mac"])
    assert search.waiting == 0
    assert search._cancel_timer is None

    await advance(hass, freezer, SEARCH_INTERVAL)

    assert len(discovery.search_endpoints) == searches


async def test_camera_added_by_hand_while_offered(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    wires: list[object],
    log_hunt: None,
) -> None:
    """Test that a camera the search offers can be set up by hand all the same.

    The offer, which the user left aside, does not stop the flow of the
    user, and goes once the entry exists.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))
    wires.append(
        wire_of(
            aioclient_mock,
            own_device(fake_device, GARDEN_APART, by_id=False),
            TapoKasaEncryption.PASSTHROUGH,
            GARDEN_HOST,
        )
    )
    await _async_set_up(hass, mock_config_entry)
    assert _open(hass) == {garden_mac: SOURCE_INTEGRATION_DISCOVERY}

    result = await _async_add_by_hand(hass, GARDEN_HOST)

    assert result["result"].unique_id == garden_mac
    assert _open(hass) == {}
    assert len(started) == 1


async def _async_add_by_hand(hass: HomeAssistant, host: str) -> ConfigFlowResult:
    """Go through the steps of the user flow of a camera, at its address."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        (flow_id := result["flow_id"]), {CONF_HOST: host}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    with patch(
        f"custom_components.{DOMAIN}.config_flow.async_check_stream_client_error"
    ):
        result = await hass.config_entries.flow.async_configure(flow_id)
        assert result["step_id"] == "cloud_password"
        result = await hass.config_entries.flow.async_configure(
            flow_id, {CONF_PASSWORD: PASSWORD}
        )
        assert result["step_id"] == "stream"
        result = await hass.config_entries.flow.async_configure(flow_id, STREAM_ACCOUNT)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    return result


async def test_entries_of_other_integrations_not_followed(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that only a change of an entry of the integration makes the search look again.

    A change of an entry of another integration tells nothing of which
    cameras have an entry, while a change of an ignored offer does.
    """
    other = MockConfigEntry(domain="other", title="Other")
    other.add_to_hass(hass)
    ignored = _ignored(hass, mac_identifier(OTHER_MACS["doorbell"]))
    search = await _async_set_up(hass, mock_config_entry)

    with patch.object(search, "_async_look", wraps=search._async_look) as look:
        hass.config_entries.async_update_entry(other, title="Other device")
        look.assert_not_called()
        hass.config_entries.async_update_entry(ignored, title="Front doorbell")
        look.assert_called()


@pytest.mark.parametrize(
    ("adapter_network", "sleeper_network", "swept"),
    [
        pytest.param(HUB_NETWORK, None, False, id="broadcast"),
        pytest.param(UPPER_HALF, None, True, id="after_a_sweep"),
    ],
)
async def test_battery_camera_found_by_the_second_broadcast(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    sleeper_network: IPv4Network | None,
    swept: bool,
    log_hunt: None,
) -> None:
    """Test that a battery camera asleep is found by the broadcast of the second search.

    It answers on the second port alone, which the broadcast of the search
    of the setup does not reach, nor its sweep when it swept: the
    broadcast of the next search, 15 minutes later, does.
    """
    discovery.neighbours.append(
        _camera(
            fake_device,
            GARDEN_APART,
            SLEEPER_HOST,
            network_of=sleeper_network,
            ports=DISCOVERY_PORTS[1:],
        )
    )

    search = await _async_set_up(hass, mock_config_entry)

    assert started == []
    assert search.swept is swept

    await advance(hass, freezer, SEARCH_INTERVAL)

    assert _broadcast_ports(discovery) == list(DISCOVERY_PORTS)
    assert _offers(started) == {
        _listed_mac(fake_device, GARDEN_APART): (
            "discovery_confirm_hub",
            {"name": "Garden camera", "host": SLEEPER_HOST, "hub": HUB_TITLE},
        )
    }


@pytest.mark.parametrize("adapter_network", [None])
async def test_battery_camera_found_by_the_second_sweep(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test that a battery camera asleep on the network of a swept hub is found by the second sweep.

    No broadcast reaches it, and the sweep of the setup does not reach the
    second port: the sweep 6 hours later does.
    """
    discovery.neighbours.append(
        _camera(fake_device, GARDEN_APART, GARDEN_HOST, ports=DISCOVERY_PORTS[1:])
    )
    await _async_set_up(hass, mock_config_entry)

    for _ in range(SWEEP_INTERVAL // SEARCH_INTERVAL - 1):
        await advance(hass, freezer, SEARCH_INTERVAL)
        assert started == []
    await advance(hass, freezer, SEARCH_INTERVAL)

    assert _sweep_ports(discovery) == list(DISCOVERY_PORTS)
    assert [data[CONF_MAC] for data, _ in started] == [
        _listed_mac(fake_device, GARDEN_APART)
    ]


async def test_other_devices_offered_once_per_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test that the other devices that answer a search are offered once per setup of the hub.

    A chime, a hub and a camera no hub lists, each without entry, are
    offered with the steps of DHCP discovery under the model they
    announced. A plug, a doorbell with an ignored entry and a device without
    a usable address are not. Offers left open or ended are not made again
    by the searches that follow, until the next setup of the hub entry.
    """
    _ignored(hass, mac_identifier(OTHER_MACS["doorbell"]))
    discovery.neighbours += [
        _other("chime", CHIME),
        _other("hub", HUB),
        _other("camera", CAMERA),
        _other("plug", description("SMART.TAPOPLUG", "P110(EU)")),
        _other("doorbell", description("SMART.TAPODOORBELL", "D230(EU)")),
        _other("zero", CAMERA),
    ]
    offered = {
        mac_identifier(OTHER_MACS[kind]): (
            "discovery_confirm",
            {"name": name, "host": OTHER_HOSTS[kind]},
        )
        for kind, name in (("chime", "D100C"), ("hub", "H100"), ("camera", "C210"))
    }

    search = await _async_set_up(hass, mock_config_entry)

    assert _offers(started) == offered
    assert {data[CONF_MAC]: data[CONF_NAME] for data, _ in started} == {
        mac: placeholders["name"] for mac, (_, placeholders) in offered.items()
    }
    assert (search.others, search.found) == (3, 0)
    assert (
        logging.DEBUG,
        "Offering to set up a D100C found on the network",
    ) in _search_logs(caplog)

    hass.config_entries.flow.async_abort(
        _flow_id(hass, mac_identifier(OTHER_MACS["chime"]))
    )
    for _ in DISCOVERY_PORTS:
        await advance(hass, freezer, SEARCH_INTERVAL)

    assert _broadcast_ports(discovery) == [*DISCOVERY_PORTS, DISCOVERY_PORTS[0]]
    assert len(started) == 3
    assert search.others == 3

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    search = _search_of(mock_config_entry)
    assert search.others == 1
    assert [data[CONF_MAC] for data, _ in started].count(
        mac_identifier(OTHER_MACS["chime"])
    ) == 2


async def test_other_device_offered_again_once_its_entry_is_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
) -> None:
    """Test that a device no hub lists is offered again once its entry is removed.

    Its offer was closed, then ignored: the entry, gone since, took the place
    of that offer, so that the next search that reaches the device offers it
    again in the same setup of the hub entry.
    """
    mac = mac_identifier(OTHER_MACS["camera"])
    discovery.neighbours.append(_other("camera", CAMERA))
    search = await _async_set_up(hass, mock_config_entry)
    hass.config_entries.flow.async_abort(_flow_id(hass, mac))

    ignored = _ignored(hass, mac)
    search.async_follow()
    await hass.config_entries.async_remove(ignored.entry_id)
    for _ in DISCOVERY_PORTS:
        await advance(hass, freezer, SEARCH_INTERVAL)

    assert [data[CONF_MAC] for data, _ in started] == [mac] * 2
    assert mac in _open(hass)
    assert search.others == 2


async def test_crowd_of_forged_devices_hides_no_device_of_the_user(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
) -> None:
    """Test a search answered first by more forged devices than it keeps.

    The camera the hub lists and the device of an entry in setup retry,
    which the hub does not list, answer after them: the camera is offered
    and the entry gets the address of its device all the same.
    """
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, PORCH_APART, reachable=False, by_id=False
    )
    wire_of(aioclient_mock, own.device, TapoKasaEncryption.PASSTHROUGH, PORCH_HOST)
    discovery.neighbours += [
        DiscoveryNeighbour(
            host=FORGER_HOST,
            network=HUB_NETWORK,
            description=CAMERA | {"mac": OTHER_MACS["camera"]},
            extra=tuple(
                (
                    FORGER_HOST,
                    answer(
                        {
                            "result": CAMERA
                            | {"mac": f"02-00-00-01-{high:02X}-{low:02X}"}
                        }
                    ),
                )
                for high, low in (divmod(number, 256) for number in range(300))
            ),
        ),
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]
    _relist(fake_device, _without(PORCH_APART))

    search = await _async_set_up(hass, mock_config_entry)

    assert (search.found, search.others) == (1, 32)
    assert _listed_mac(fake_device, GARDEN_APART) in _open(hass)
    assert own.entry.data[CONF_HOST] == PORCH_HOST
    assert own.entry.state is ConfigEntryState.LOADED


async def test_offers_of_forged_devices_bounded(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test that a host that announces many devices starts a bounded number of offers.

    It answers before the camera the hub lists, which is offered all the
    same, by the same search as by one the bound was reached before. The
    bound is logged once per setup of the hub entry.
    """
    host = OTHER_HOSTS["camera"]
    discovery.neighbours[:] = [
        DiscoveryNeighbour(
            host=host,
            network=HUB_NETWORK,
            ports=DISCOVERY_PORTS,
            description=CAMERA | {"mac": OTHER_MACS["camera"]},
            extra=tuple(
                (
                    host,
                    answer(
                        {"result": CAMERA | {"mac": f"00-00-5E-00-53-{number:02X}"}}
                    ),
                )
                for number in range(0x90, 0xC8)
            ),
        ),
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
    ]
    capped = (
        logging.DEBUG,
        "Offering no other device found on the network, since 32 were offered since"
        f" {HUB_TITLE} was set up",
    )

    search = await _async_set_up(hass, mock_config_entry)

    assert (search.others, search.found) == (32, 1)
    assert len(started) == 33
    assert _listed_mac(fake_device, GARDEN_APART) in _open(hass)
    assert _search_logs(caplog).count(capped) == 1

    discovery.neighbours.append(
        _camera(fake_device, PORCH_APART, PORCH_HOST, ports=DISCOVERY_PORTS[1:])
    )
    await advance(hass, freezer, SEARCH_INTERVAL)

    assert (search.others, search.found) == (32, 2)
    assert len(started) == 34
    assert _listed_mac(fake_device, PORCH_APART) in _open(hass)
    assert _search_logs(caplog).count(capped) == 1


@pytest.mark.parametrize(
    "model",
    [
        pytest.param(None, id="none"),
        pytest.param("<img src=https://192.0.2.71/x>", id="markup"),
        pytest.param("C210 https://192.0.2.71/login", id="link"),
        pytest.param("C210\nERROR (MainThread) [homeassistant] Forged", id="two_lines"),
        pytest.param("C210\ud83d", id="half_a_character"),
        pytest.param("C" * 65, id="too_long"),
    ],
)
async def test_other_device_without_model_offered_as_a_device(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    model: str | None,
) -> None:
    """Test that another device that announces no model is offered under its manufacturer.

    So is one whose model reads like none, which any host may announce: it
    reaches neither the offer nor the log.
    """
    discovery.neighbours.append(_other("camera", CAMERA | {"device_model": model}))

    await _async_set_up(hass, mock_config_entry)

    assert _offers(started) == {
        mac_identifier(OTHER_MACS["camera"]): (
            "discovery_confirm",
            {"name": MANUFACTURER, "host": OTHER_HOSTS["camera"]},
        )
    }
    assert [data for data, _ in started] == [
        {
            CONF_HOST: OTHER_HOSTS["camera"],
            CONF_MAC: mac_identifier(OTHER_MACS["camera"]),
        }
    ]
    assert (
        logging.DEBUG,
        "Offering to set up a device found on the network",
    ) in _search_logs(caplog)


@pytest.mark.parametrize("ended", [True, False], ids=["ended", "open"])
async def test_device_offered_before_the_hub_lists_it(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    ended: bool,
    log_hunt: None,
) -> None:
    """Test a camera offered as another device, then listed by the hub.

    Once its first offer ended without an entry, it is searched for as soon
    as the hub lists it and offered again, under its name and with the name
    of the hub. An offer still open stays the only one, and takes both names
    once it is opened again.
    """
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
        _shed(),
    ]
    search = await _async_set_up(hass, mock_config_entry)
    shed_mac = mac_identifier(SHED_ENTRY["mac"])
    assert _offers(started)[shed_mac] == (
        "discovery_confirm",
        {"name": "C260", "host": SHED_HOST},
    )
    if ended:
        hass.config_entries.flow.async_abort(_flow_id(hass, shed_mac))

    _relist(fake_device, _with_shed)
    await advance(hass, freezer, REFRESH)

    assert _broadcast_ports(discovery) == [DISCOVERY_PORTS[0]] * (1 + ended)
    assert (search.found, search.others) == (2 + ended, 1)
    assert len(started) == 3 + ended
    named = (
        "discovery_confirm_hub",
        {"name": "Shed camera", "host": SHED_HOST, "hub": HUB_TITLE},
    )
    assert _offers(started)[shed_mac] == (
        named if ended else ("discovery_confirm", {"name": "C260", "host": SHED_HOST})
    )
    opened = await hass.config_entries.flow.async_configure(_flow_id(hass, shed_mac))
    assert (opened["step_id"], opened["description_placeholders"]) == named


async def test_offer_under_the_name_of_the_user(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
) -> None:
    """Test that a camera the user renamed in Home Assistant is offered under that name."""
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    ignored = _ignored(hass, garden_mac)
    discovery.neighbours.append(_camera(fake_device, GARDEN_APART, GARDEN_HOST))
    await _async_set_up(hass, mock_config_entry)
    (garden,) = device_registry.async_get_devices(identifiers={(DOMAIN, garden_mac)})
    device_registry.async_update_device(garden.id, name_by_user="Orchard")

    await hass.config_entries.async_remove(ignored.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _offers(started)[garden_mac] == (
        "discovery_confirm_hub",
        {"name": "Orchard", "host": GARDEN_HOST, "hub": HUB_TITLE},
    )


async def test_refresh_of_the_hub_resumes_the_search(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    log_hunt: None,
) -> None:
    """Test that the search goes on after a flow of the last camera ends without an entry.

    A DHCP flow of the only camera to find is open at a tick, which stops
    the timer. Nothing tells the search that the flow ended, and the entries
    do not change: the next refresh of the hub that changes its data does,
    and the camera is searched for again every 15 minutes. The camera is on a
    network the broadcast does not reach, so that only the probe of its
    address finds it.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    _ignored(hass, _listed_mac(fake_device, PORCH_APART))
    discovery.neighbours.append(
        _camera(fake_device, GARDEN_APART, GARDEN_HOST, network_of=UPPER_HALF)
    )
    search = await _async_set_up(hass, mock_config_entry)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=GARDEN_HOST,
            hostname="c260_00c260",
            macaddress=garden_mac.replace(":", ""),
        ),
    )
    assert result["type"] is FlowResultType.FORM
    await advance(hass, freezer, SEARCH_INTERVAL)
    assert (search.waiting, len(discovery.search_endpoints)) == (0, 1)
    assert search._cancel_timer is None

    hass.config_entries.flow.async_abort(result["flow_id"])
    _relist(fake_device, _changed(PORCH_APART, alias="Gate camera"))
    await advance(hass, freezer, REFRESH)

    assert (search.waiting, len(discovery.search_endpoints)) == (1, 1)
    await advance(hass, freezer, SEARCH_INTERVAL)
    assert (search.waiting, len(discovery.search_endpoints)) == (1, 2)


async def test_host_that_identifies_as_another_device_dropped(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test that a host that takes the address of a device once offered moves no entry.

    It answers the search as a camera without entry, then the probe of its
    offer as the camera of an entry that works: the offer is dropped, and the
    entry keeps its host and stays loaded.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, GARDEN_APART, reachable=True, by_id=False
    )
    host = own.entry.data[CONF_HOST]
    camera = _camera(fake_device, GARDEN_APART, FORGER_HOST)
    discovery.neighbours.append(
        DiscoveryNeighbour(
            host=FORGER_HOST,
            network=HUB_NETWORK,
            description=camera.description | {"mac": OTHER_MACS["camera"]},
            probed=camera.description,
        )
    )
    assert await hass.config_entries.async_setup(own.entry.entry_id)
    states = entered_states(own.entry)

    await _async_set_up(hass, mock_config_entry)

    assert own.entry.unique_id == garden_mac
    assert [
        (data[CONF_MAC], result["type"], result["reason"]) for data, result in started
    ] == [
        (
            mac_identifier(OTHER_MACS["camera"]),
            FlowResultType.ABORT,
            "unsupported_device",
        )
    ]
    assert own.entry.data[CONF_HOST] == host
    assert states == []
    assert own.entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("source", [SOURCE_DHCP, SOURCE_INTEGRATION_DISCOVERY])
async def test_listed_camera_that_logs_in_as_another_one(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    source: str,
) -> None:
    """Test a camera discovered under the MAC address of another camera of its hub.

    It answers no probe, so that only its login tells which one it is. The
    offer of the search is dropped, since any host may answer the search. A
    camera whose address comes from a lease is set up under its own MAC
    address, and its hub is named again before it is added, with the name of
    this camera, since the first confirmation was about the other one.
    """
    garden_mac, porch_mac = (
        _listed_mac(fake_device, device_id) for device_id in (GARDEN_APART, PORCH_APART)
    )
    wire_of(
        aioclient_mock,
        own_device(fake_device, PORCH_APART, by_id=False),
        TapoKasaEncryption.PASSTHROUGH,
        PORCH_HOST,
    )
    if source == SOURCE_INTEGRATION_DISCOVERY:
        discovery.neighbours.append(_camera(fake_device, GARDEN_APART, PORCH_HOST))
    with patch.object(probe, "_async_discover", AsyncMock(return_value=None)):
        await _async_set_up(hass, mock_config_entry)
        if source == SOURCE_DHCP:
            await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_DHCP},
                data=DhcpServiceInfo(
                    ip=PORCH_HOST,
                    hostname="c260_00c260",
                    macaddress=garden_mac.replace(":", ""),
                ),
            )
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["step_id"] == "discovery_confirm_hub"

    await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_PASSWORD: PASSWORD}
    )
    if source == SOURCE_DHCP:
        assert (result["step_id"], result["description_placeholders"]) == (
            "hub_confirm",
            {"name": "Porch camera", "host": PORCH_HOST, "hub": HUB_TITLE},
        )
        result = await _async_confirm(hass, flow["flow_id"], "stream")
        assert result["result"].unique_id == porch_mac
        return
    assert (result["type"], result["reason"]) == (
        FlowResultType.ABORT,
        "unsupported_device",
    )
    assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]


@pytest.mark.parametrize("source", [SOURCE_DHCP, SOURCE_INTEGRATION_DISCOVERY])
async def test_listed_camera_that_identifies_as_another_family_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    source: str,
    log_hunt: None,
) -> None:
    """Test that a host that poses as a camera the hub lists is asked no account for.

    It has the address of the camera and identifies as a chime, whose login
    takes the e-mail address and the password of the TP-Link account: the
    flow is dropped before any form, whatever discovered the host.
    """
    camera = _camera(fake_device, GARDEN_APART, FORGER_HOST)
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    discovery.neighbours.append(
        DiscoveryNeighbour(
            host=FORGER_HOST,
            network=UPPER_HALF if source == SOURCE_DHCP else HUB_NETWORK,
            description=camera.description,
            probed=CHIME | {"mac": camera.description["mac"]},
        )
    )
    await _async_set_up(hass, mock_config_entry)

    if source == SOURCE_DHCP:
        assert started == []
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=FORGER_HOST,
                hostname="c260_00c260",
                macaddress=garden_mac.replace(":", ""),
            ),
        )
    else:
        ((data, result),) = started
        assert data[CONF_MAC] == garden_mac

    assert (result["type"], result["reason"]) == (
        FlowResultType.ABORT,
        "unsupported_device",
    )
    assert _open(hass) == {}


async def test_offer_dropped_once_the_hub_lists_another_family(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    log_hunt: None,
) -> None:
    """Test that an offer made before the setup of the hub is held to what the hub lists.

    A chime is offered under the address of a camera while no hub is set up.
    Once the hub lists the camera, the offer asks no account: it is dropped as
    it is opened.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    discovery.neighbours.append(
        DiscoveryNeighbour(
            host=FORGER_HOST,
            network=UPPER_HALF,
            description=CHIME | {"mac": garden_mac},
        )
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=FORGER_HOST,
            hostname="d100c_00d100",
            macaddress=garden_mac.replace(":", ""),
        ),
    )
    assert result["step_id"] == "discovery_confirm"
    await _async_set_up(hass, mock_config_entry)

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert (result["type"], result["reason"]) == (
        FlowResultType.ABORT,
        "unsupported_device",
    )
    assert _open(hass) == {}


@pytest.mark.parametrize(
    ("adapter_network", "followed"),
    [
        pytest.param(HUB_NETWORK, False, id="outside_the_networks"),
        pytest.param(SHARED_NETWORK, True, id="on_a_network"),
    ],
)
async def test_answer_from_an_address_that_is_not_private(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    adapter_network: IPv4Network,
    followed: bool,
) -> None:
    """Test that an answer from an address that is not private only counts on a network of Home Assistant.

    A forged source outside of them moves no entry in setup retry and
    offers no camera, so that no account is sent out of the local network.
    """
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, GARDEN_APART, reachable=False, by_id=False
    )
    host = own.entry.data[CONF_HOST]
    shared = str(SHARED_NETWORK[61])
    wire_of(aioclient_mock, own.device, TapoKasaEncryption.PASSTHROUGH, shared)
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, shared, network_of=adapter_network),
        _camera(
            fake_device,
            PORCH_APART,
            str(SHARED_NETWORK[62]),
            network_of=adapter_network,
        ),
    ]

    search = await _async_set_up(hass, mock_config_entry)

    assert own.entry.data[CONF_HOST] == (shared if followed else host)
    assert search.found == followed
    assert len(started) == 2 * followed


async def test_device_answering_two_hub_searches_offered_once(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    wires: list[object],
    log_hunt: None,
) -> None:
    """Test that a device the searches of two hub entries find is offered once.

    The second flow is either not started, with the same data as the first,
    or aborted, as the first one sets the device up.
    """
    content = fixture_content(GENERAL_HUB)
    responses = content["responses"]
    responses["getDeviceInfo"]["device_info"]["basic_info"] |= {
        "mac": SECOND_MAC,
        "dev_id": "5B" * 20,
        "device_alias": "Stair base",
        "device_name": "Stair base",
    }
    section, member = catalog.GENERAL_LIST_PATH
    responses[catalog.GENERAL_CAMERAS.method][section][member] = [
        entry
        | {
            "device_id": f"{index}C" * 20,
            "mac": f"00-00-5E-00-53-C{index}",
            "alias": f"Stair camera {index}",
            "parent_device_id": "5B" * 20,
        }
        for index, entry in enumerate(
            responses[catalog.GENERAL_CAMERAS.method][section][member], start=1
        )
    ]
    second = FakeDevice.from_content(content)
    wires.append(
        wire_of(aioclient_mock, second, TapoKasaEncryption.PASSTHROUGH, SECOND_HOST)
    )
    MockConfigEntry(
        domain=DOMAIN,
        entry_id=SECOND_ENTRY_ID,
        unique_id=mac_identifier(SECOND_MAC),
        title="Stair base",
        data=entry_data(
            second, TapoKasaEncryption.PASSTHROUGH, **{CONF_HOST: SECOND_HOST}
        ),
    ).add_to_hass(hass)
    discovery.neighbours.append(_other("chime", CHIME))

    await _async_set_up(hass, mock_config_entry)

    second_entry = hass.config_entries.async_get_entry(SECOND_ENTRY_ID)
    assert second_entry is not None
    assert second_entry.state is ConfigEntryState.LOADED
    search = _search_of(second_entry)
    assert search.waiting == 2
    assert len(discovery.search_endpoints) == 2
    assert _open(hass) == {
        mac_identifier(OTHER_MACS["chime"]): SOURCE_INTEGRATION_DISCOVERY
    }
    assert [
        result["reason"]
        for _, result in started
        if result["type"] is FlowResultType.ABORT
    ] in ([], ["already_in_progress"])


async def test_aborted_offer_not_made_again_until_relisted(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    log_hunt: None,
) -> None:
    """Test a camera whose offer aborted during the identification.

    The camera, restarting, answers the search but neither the probe of its
    address nor HTTP: no entry comes of it, and it is neither searched for
    nor offered again in this setup of the hub entry, the timer stopping
    once no camera is left, while its diagnostics tell it was found. DHCP
    discovery still offers it once it answers again. Once the hub stops
    listing it and lists it again, it is a gain, searched for and offered
    again.
    """
    garden_mac = _listed_mac(fake_device, GARDEN_APART)
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]
    _unreachable(aioclient_mock, GARDEN_HOST)
    discover = probe._async_discover

    async def restarting(host: str) -> JsonObject | None:
        """Leave the probe of the garden camera unanswered, as it restarts."""
        return None if host == GARDEN_HOST else await discover(host)

    with patch.object(probe, "_async_discover", restarting):
        search = await _async_set_up(hass, mock_config_entry)

    reasons = {data[CONF_MAC]: result.get("reason") for data, result in started}
    assert reasons[garden_mac] == "cannot_connect"
    assert garden_mac not in _open(hass)
    assert garden_mac in search.offered

    await advance(hass, freezer, SEARCH_INTERVAL)

    assert len(discovery.search_endpoints) == 1
    assert search.waiting == 0
    assert search._cancel_timer is None
    diagnostics = await _async_hub_diagnostics(hass, mock_config_entry)
    assert [paired["found_on_network"] for paired in diagnostics["paired"]] == [
        True,
        True,
    ]
    dhcp = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=GARDEN_HOST,
            hostname="c260_00c260",
            macaddress=garden_mac.replace(":", ""),
        ),
    )
    assert dhcp["step_id"] == "discovery_confirm_hub"
    hass.config_entries.flow.async_abort(dhcp["flow_id"])

    _relist(fake_device, _without(GARDEN_APART))
    for _ in range(UNLISTING_REFRESHES):
        await advance(hass, freezer, REFRESH)
    assert garden_mac not in search.offered
    _relist(
        fake_device,
        lambda _: [*general_entries(FakeDevice.load(GENERAL_HUB).responses)],
    )
    await advance(hass, freezer, REFRESH)

    assert len(discovery.search_endpoints) == 2
    assert search.found == 3
    assert _open(hass)[garden_mac] == SOURCE_INTEGRATION_DISCOVERY


async def test_camera_answering_with_its_own_address(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    started: list[tuple[dict[str, Any], ConfigFlowResult]],
    wires: list[object],
    log_hunt: None,
) -> None:
    """Test a camera the hub lists that answers with an address the hub lists for no device.

    It is offered as another device, under the model it announced, and the
    hub is named once the login revealed the identifier the hub lists the
    camera under. Its entry claims the camera by that identifier as it is
    added, which stops the timer once no camera is left.
    """
    garden = own_device(fake_device, GARDEN_APART, by_id=True)
    wires.append(
        wire_of(aioclient_mock, garden, TapoKasaEncryption.PASSTHROUGH, GARDEN_HOST)
    )
    discovery.neighbours += [
        _camera(fake_device, GARDEN_APART, GARDEN_HOST, by_id=True),
        _camera(fake_device, PORCH_APART, PORCH_HOST),
    ]
    garden_mac = mac_identifier(identity(garden)["mac"])
    search = await _async_set_up(hass, mock_config_entry)

    assert _offers(started)[garden_mac] == (
        "discovery_confirm",
        {"name": "C260", "host": GARDEN_HOST},
    )
    assert (search.found, search.others) == (1, 1)
    assert search._cancel_timer is not None

    with patch(
        f"custom_components.{DOMAIN}.config_flow.async_check_stream_client_error"
    ):
        result = await hass.config_entries.flow.async_configure(
            _flow_id(hass, garden_mac), {}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: PASSWORD}
        )
        assert result["step_id"] == "hub_confirm"
        assert result["description_placeholders"] == {
            "name": "Garden camera",
            "host": GARDEN_HOST,
            "hub": HUB_TITLE,
        }
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], STREAM_ACCOUNT
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data[CONF_DEVICE_ID] == GARDEN_APART
    assert search.waiting == 0
    assert search._cancel_timer is None


@pytest.mark.parametrize(
    "claim", ["disabled_by_id", "setup_error_by_id", "root_identifier", "unique_id"]
)
async def test_camera_claimed_by_another_entry_not_searched(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    claim: str,
) -> None:
    """Test that a camera another entry claims leaves the search, whatever the state of that entry.

    The entry claims it by the identifier the hub lists the camera under,
    disabled or failed, by its unique id being the root identifier the
    registry device of the camera carries, or by its unique id being the
    address the hub lists the camera with.
    """
    search = await _async_set_up(hass, mock_config_entry)
    assert search.waiting == 2
    match claim:
        case "disabled_by_id" | "setup_error_by_id":
            own = await async_add_own_entry(
                hass, aioclient_mock, fake_device, GARDEN_APART, reachable=True
            )
            if claim == "disabled_by_id":
                await hass.config_entries.async_set_disabled_by(
                    own.entry.entry_id, ConfigEntryDisabler.USER
                )
            else:
                own.entry.mock_state(hass, ConfigEntryState.SETUP_ERROR)
        case "root_identifier":
            MockConfigEntry(
                domain=DOMAIN,
                unique_id=ROOT_ID,
                title="Garden",
                data=_claiming_data(fake_device),
                disabled_by=ConfigEntryDisabler.USER,
            ).add_to_hass(hass)
            (garden,) = device_registry.async_get_devices(
                identifiers={(DOMAIN, _listed_mac(fake_device, GARDEN_APART))}
            )
            device_registry.async_update_device(
                garden.id, new_identifiers={*garden.identifiers, (DOMAIN, ROOT_ID)}
            )
            search.async_follow()
        case _:
            await hass.config_entries.async_add(
                MockConfigEntry(
                    domain=DOMAIN,
                    unique_id=_listed_mac(fake_device, GARDEN_APART),
                    title="Garden",
                    data=_claiming_data(fake_device),
                    disabled_by=ConfigEntryDisabler.USER,
                )
            )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert search._listed.keys() == {_listed_mac(fake_device, PORCH_APART)}
    assert search.waiting == 1


def _claiming_data(fake: FakeDevice) -> dict[str, Any]:
    """Return the data of an entry of the garden camera that keeps no identifier the hub lists."""
    return entry_data(
        own_device(fake, GARDEN_APART, by_id=False),
        TapoKasaEncryption.PASSTHROUGH,
        **{CONF_HOST: GARDEN_HOST},
    )


@pytest.mark.parametrize(
    ("edit", "searched"),
    [
        pytest.param(
            _changed(PORCH_APART, mac="02-00-00-00-C2-60"),
            (),
            id="address_listed_twice",
        ),
        pytest.param(
            _changed(GARDEN_APART, mac="02-00-00-00-A5-02"),
            (PORCH_APART,),
            id="address_of_the_hub",
        ),
    ],
)
async def test_camera_without_an_address_of_its_own_not_searched(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    edit: Callable[[list[JsonObject]], list[JsonObject]],
    searched: tuple[str, ...],
) -> None:
    """Test that a camera whose listed address tells it apart from no other device is not searched.

    A hub that lists no camera to search for sends nothing.
    """
    _relist(fake_device, edit)

    search = await _async_set_up(hass, mock_config_entry)

    assert search._listed.keys() == {
        _listed_mac(fake_device, device_id) for device_id in searched
    }
    assert search.waiting == len(searched)
    assert len(discovery.search_endpoints) == min(len(searched), 1)


async def test_camera_the_hub_keeps_under_its_link_not_searched(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a camera the hub keeps under its link rather than its address is not searched.

    The record of the hub entry keys the camera by its link, which its
    coordinator then has as its identifier.
    """
    assert mock_config_entry.unique_id is not None
    link = link_identifier(mock_config_entry.unique_id, GARDEN_APART)
    hass_storage[RECORD] = {
        "version": RECORD_VERSION,
        "minor_version": 1,
        "key": RECORD,
        "data": {
            "products": {GARDEN_APART: {"key": link, "apart": True}},
            "inherited": [],
        },
    }

    search = await _async_set_up(hass, mock_config_entry)

    assert mock_config_entry.runtime_data.coordinators[GARDEN_APART].identifier == link
    assert search._listed.keys() == {_listed_mac(fake_device, PORCH_APART)}
