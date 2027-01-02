"""Tests for the config flow of the Tapo / Kasa integration.

The device is identified by the real probe, over the UDP fake when a test
gives it a description and over the HTTP fakes otherwise, and logged in to by
the real client. Only the opening of a video stream, which goes through
ffmpeg, is replaced.

Hubs go through the same flows as the other devices, on every fixture of a
hub: the sensor hubs on each of their login schemes, the camera hubs on
theirs. The DHCP matchers are read from the manifest as Home Assistant loads
them, and matched against host names the way its DHCP watcher matches them.
"""

from base64 import b64decode
from collections.abc import Callable, Generator, Mapping
from fnmatch import fnmatchcase
from functools import cache, partial
from http import HTTPStatus
from json import loads
from pathlib import Path
import re
from string import Formatter
from typing import Any, Final
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientConnectionError
import av
from custom_components.tapo_kasa import async_setup_entry, config_flow
from custom_components.tapo_kasa.client import (
    TapoKasaAuthError,
    TapoKasaChildFailureError,
    TapoKasaChildOfflineError,
    TapoKasaCompatibilityError,
    TapoKasaConnectionError,
    TapoKasaCredentials,
    TapoKasaCrossedLoginError,
    TapoKasaDeviceError,
    TapoKasaDeviceKind,
    TapoKasaDialect,
    TapoKasaDroppedError,
    TapoKasaEncryption,
    TapoKasaError,
    TapoKasaInvalidParamsError,
    TapoKasaLockoutError,
    TapoKasaMethodError,
    TapoKasaNoPictureError,
    TapoKasaOtherDeviceError,
    TapoKasaRateError,
    TapoKasaRefusedError,
    TapoKasaResponseError,
    TapoKasaRetryableError,
    TapoKasaSessionLostError,
    TapoKasaStreamBusyError,
    TapoKasaStreamLockedError,
    TapoKasaTimeoutError,
    TapoKasaUnsupportedError,
    async_connect,
    transport as transport_module,
)
from custom_components.tapo_kasa.client.const import LOCKOUT_DELAY
from custom_components.tapo_kasa.client.onvif import TapoKasaOnvifSubscriptionError
from custom_components.tapo_kasa.const import (
    CONF_CONNECTION,
    CONF_KIND,
    CONF_STREAM_PASSWORD,
    CONF_STREAM_USERNAME,
    CONF_TIME_SYNC,
    DOMAIN,
    MANUFACTURER,
)
from custom_components.tapo_kasa.coordinator import TapoKasaRuntimeData
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

import homeassistant.components
from homeassistant.components.stream import (
    StreamClientError,
    StreamOpenClientError,
    async_check_stream_client_error,
)
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_IGNORE,
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MAC,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.loader import async_get_dhcp
from homeassistant.setup import async_setup_component

from .conftest import (
    ACCOUNT,
    ENTRY_ID,
    HUB_CAMERA_ID,
    HUB_FIXTURE,
    SUSPENSION,
    Wire,
    config_entry_of,
    connection_of,
    entry_data,
    fixtures_to_set_up,
    identity,
)
from .fake_device import CHILD_LIST, COMPONENT_LIST, HUB_FIXTURES, FakeDevice
from .wire_aes import AesWire
from .wire_discovery import (
    CAMERA,
    CAMERA_SPAKE,
    CHIME,
    CHIME_SPAKE,
    HUB as KEY_EXCHANGE_HUB,
    DiscoveryWire,
)
from .wire_klap import HANDSHAKE1, HANDSHAKE2, HTML_PAGE, KlapWire
from .wire_passthrough import HOST, PASSWORD, PassthroughWire, WireStep
from .wire_tpap import FRAME, Status, TpapWire

pytestmark = pytest.mark.usefixtures("mock_setup_entry", "stream_check")

# Texts of the integration, in which every step, error and abort of a flow
# must have its entry.
STRINGS: Final = loads(
    Path(config_flow.__file__)
    .with_name("translations")
    .joinpath("en.json")
    .read_text(encoding="utf-8")
)

# Directory of the integrations of Home Assistant, one of which words the
# aborts that every integration shares, such as a successful
# reauthentication.
COMPONENTS: Final = Path(homeassistant.components.__file__).parent

# Address where nothing usable answers, and former address of a device that
# has an entry.
OTHER_HOST: Final = "192.0.2.11"
FORMER_HOST: Final = "192.0.2.99"

# Address under which the TPAP fake is registered when it answers for HOST.
TPAP_HOST: Final = "192.0.2.12"

# Address at which the camera paired with the hub of the camera family
# announces itself, the hub answering at HOST.
PAIRED_HOST: Final = "192.0.2.43"

# Requests of the identification over HTTP, by the address OTHER_HOST is asked
# at: the discover request of the SPAKE2+ login, the first exchange of a KLAP
# handshake and the first request of a camera login.
DISCOVER_REQUEST: Final = f"http://{OTHER_HOST}:80"
KLAP_REQUEST: Final = f"http://{OTHER_HOST}:80/app/handshake1"
CAMERA_REQUEST: Final = f"https://{OTHER_HOST}:443"

# Answer of a device of the SMART dialect to the discover request of the
# SPAKE2+ login while its logins are suspended for three more minutes.
SUSPENDED_DISCOVER: Final = {
    "error_code": -2101,
    "error_info": {"lockedMinute": 3, "remainAttempts": 0},
}

# Answer of firmware without the SPAKE2+ login to its discover request.
NO_SPAKE: Final = {"error_code": 1003}

# MAC addresses a DHCP announcement comes with: one in the TP-Link range of
# the sensor hubs of the Tapo line, one in that of the Kasa line, and a
# locally administered one, which no maker hands out.
TAPO_HUB_MAC: Final = "3c52a10000a1"
KASA_HUB_MAC: Final = "f0a7310000a1"
LOCAL_MAC: Final = "0200000000a1"

# MAC addresses in the other TP-Link ranges the sensor hubs are seen in: two
# of the Tapo line, where H100 and H110 units are, and two of the Kasa line,
# where KH100 units are.
TAPO_HUB_RANGE_MACS: Final = ("9ca2f40000a1", "1869450000a1")
KASA_HUB_RANGE_MACS: Final = ("a842a10000a1", "0cef150000a1")

# Fixtures of every hub the integration sets up, sensor hubs and camera hubs
# alike, on each of their login schemes.
HUBS: Final = fixtures_to_set_up(HUB_FIXTURES)

# Failures of the client that only tell that the device could not be used as
# asked, for which the generic key stands during the identification and at
# login alike.
GENERIC_FAILURES: Final = (
    TapoKasaError(),
    TapoKasaConnectionError(),
    TapoKasaRefusedError(),
    TapoKasaStreamBusyError(),
    TapoKasaStreamLockedError(),
    TapoKasaNoPictureError(),
    TapoKasaTimeoutError(),
    TapoKasaResponseError(),
    TapoKasaOnvifSubscriptionError(),
    TapoKasaDeviceError(code=-1),
    TapoKasaRetryableError(),
    TapoKasaSessionLostError(code=-40401),
    TapoKasaRateError(code=-40109),
    TapoKasaMethodError(code=-1002),
    TapoKasaInvalidParamsError(code=-1008),
    TapoKasaChildFailureError(code=-1301),
    TapoKasaChildOfflineError(),
    TapoKasaDroppedError(),
    TapoKasaOtherDeviceError(),
)

# Every failure of the client, with the error key it gives on a form during
# the identification and at login, and the placeholders of that key.
FAILURE_KEYS: Final = [
    *(
        pytest.param(err, "cannot_connect", "cannot_connect", {}, id=type(err).__name__)
        for err in GENERIC_FAILURES
    ),
    pytest.param(
        TapoKasaAuthError(code=-1501), "invalid_auth", "invalid_auth", {}, id="auth"
    ),
    pytest.param(
        TapoKasaCrossedLoginError(method="login"),
        "cannot_connect",
        "login_crossed",
        {},
        id="login_crossed",
    ),
    pytest.param(
        TapoKasaLockoutError(seconds=SUSPENSION),
        "account_locked",
        "account_locked",
        {"minutes": "29"},
        id="lockout",
    ),
    pytest.param(
        TapoKasaCompatibilityError(),
        "third_party_compatibility",
        "third_party_compatibility",
        {},
        id="third_party_compatibility",
    ),
    pytest.param(
        TapoKasaUnsupportedError(),
        "unsupported_device",
        "unsupported_device",
        {},
        id="unsupported_family",
    ),
    pytest.param(
        TapoKasaUnsupportedError(scheme=TapoKasaEncryption.TPAP),
        "unsupported_device",
        "login_scheme",
        {},
        id="scheme_announced",
    ),
]

# MAC address of a device that is not the simulated one, as an entry stores
# it and as a device announces it.
OTHER_MAC: Final = "02:00:00:00:99:99"
OTHER_ANNOUNCED_MAC: Final = "02-00-00-00-99-99"

# What a device that does not know its MAC address reports in its place.
UNUSABLE_MACS: Final = pytest.mark.parametrize(
    "reported",
    ["", "00-00-00-00-00-00", "FF-FF-FF-FF-FF-FF"],
    ids=["none", "zeros", "ones"],
)

# Kind and identifier of a device that is not the simulated one, as an entry
# that keeps them stores them.
OTHER_IDENTITY: Final = {
    CONF_KIND: TapoKasaDeviceKind.CHIME.value,
    CONF_DEVICE_ID: "0E" * 20,
}

# Options of an entry that has the camera account.
OPTIONS: Final = {CONF_TIME_SYNC: True}

# Camera account of the video streams, another one, and the address of the
# stream that checks the first one.
STREAM_ACCOUNT: Final = {
    CONF_STREAM_USERNAME: "viewer",
    CONF_STREAM_PASSWORD: "synthetic-stream-secret",
}
NEW_STREAM_ACCOUNT: Final = {
    CONF_STREAM_USERNAME: "watcher",
    CONF_STREAM_PASSWORD: "another-stream-secret",
}
STREAM_URL: Final = "rtsp://viewer:synthetic-stream-secret@192.0.2.10:554/stream2"

# Function of the flow that opens a video stream to check a camera account.
STREAM_CHECK: Final = (
    f"custom_components.{DOMAIN}.config_flow.async_check_stream_client_error"
)

# Function of PyAV through which the stream integration opens a stream.
AV_OPEN: Final = "homeassistant.components.stream.worker.av.open"

# Error code a camera answers to a login request it does not take, which
# announces the SPAKE2+ login.
MISSING_PARAMS: Final = -40211

# Login generation of the camera login that never sends the password in a
# form that can be replayed.
SECURE_GENERATION: Final = 3

# Port of a router forwarded to a device, which no device announces.
FORWARDED_PORT: Final = 8443

# Answers of a host to the identification over HTTP, by request, the error
# each set gives and the placeholders that come with it. A request without an
# answer finds its port closed.
IDENTIFICATION_FAILURES: Final = [
    pytest.param({}, "cannot_connect", {}, id="cannot_connect"),
    pytest.param(
        {CAMERA_REQUEST: {"json": {"error_code": -1}}, KLAP_REQUEST: {"content": b""}},
        "unsupported_device",
        {},
        id="unsupported_device",
    ),
    pytest.param(
        {DISCOVER_REQUEST: {"json": SUSPENDED_DISCOVER}},
        "account_locked",
        {"minutes": "3"},
        id="account_locked",
    ),
]


@pytest.fixture
def login_clock() -> Generator[MagicMock]:
    """Replace the clock by which suspended logins are timed by one the test sets.

    Time does not pass otherwise, so that a suspension lasts until the test
    moves the clock.
    """
    with patch.object(transport_module, "monotonic", return_value=1000.0) as clock:
        yield clock


@pytest.fixture(name="stream_check")
def stream_check_fixture() -> Generator[AsyncMock]:
    """Stand in for the opening of a video stream, successful unless told otherwise."""
    with patch(STREAM_CHECK) as check:
        yield check


@cache
def _shared_texts(domain: str) -> dict[str, Any]:
    """Return the English texts of the integration of Home Assistant named by a domain."""
    texts: dict[str, Any] = loads(
        (COMPONENTS / domain / "translations" / "en.json").read_text(encoding="utf-8")
    )
    return texts


def _translated(result: ConfigFlowResult, section: str = "config") -> ConfigFlowResult:
    """Return a flow result after checking that the integration words all of it.

    Every field of a form needs a label and a description. An abort that
    names another translation domain, as the ones Home Assistant words for
    every integration do, must be worded by that domain alone: the frontend
    reads its text there, so a text of the integration would never show.
    """
    texts = STRINGS[section]
    match result["type"]:
        case FlowResultType.FORM:
            step = texts["step"][result["step_id"]]
            assert {
                str(key) for key in getattr(result["data_schema"], "schema", {})
            } <= step.get("data", {}).keys() & step.get("data_description", {}).keys()
            assert (
                set((result["errors"] or {}).values()) <= texts.get("error", {}).keys()
            )
        case FlowResultType.MENU:
            assert (
                set(result["menu_options"])
                <= texts["step"][result["step_id"]]["menu_options"].keys()
            )
        case FlowResultType.SHOW_PROGRESS:
            assert result["progress_action"] in texts["progress"]
        case FlowResultType.ABORT if result.get("translation_domain") in (None, DOMAIN):
            assert result["reason"] in texts["abort"]
        case FlowResultType.ABORT:
            assert result["reason"] in (
                _shared_texts(result["translation_domain"])[section]["abort"].keys()
                - texts.get("abort", {}).keys()
            )
    return result


async def _async_start(
    hass: HomeAssistant, source: str = SOURCE_USER, data: Any = None
) -> ConfigFlowResult:
    """Start a config flow of the integration."""
    return _translated(
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=data
        )
    )


async def _async_submit(
    hass: HomeAssistant, result: ConfigFlowResult, user_input: dict[str, Any] | None
) -> ConfigFlowResult:
    """Submit a step of a config flow."""
    return _translated(
        await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    )


async def _async_identify(
    hass: HomeAssistant, result: ConfigFlowResult, address: dict[str, Any]
) -> ConfigFlowResult:
    """Submit an address and return the step that follows its identification."""
    result = await _async_submit(hass, result, address)
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "probe"
    assert result["description_placeholders"] == {"host": address[CONF_HOST]}
    await hass.async_block_till_done()
    return await _async_submit(hass, result, None)


async def _async_reach_login(
    hass: HomeAssistant, source: str, mac: str
) -> ConfigFlowResult:
    """Return the login step of the device at HOST, typed there or discovered.

    A discovery finds the device under the MAC address given, and is confirmed.
    """
    return (
        await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
        if source == SOURCE_USER
        else await _async_submit(
            hass, await _async_start(hass, source, _discovered(source, mac)), {}
        )
    )


def _known_by_the_hub_mac(hub: FakeDevice) -> None:
    """Let a hub know its camera by the MAC address of the hub alone.

    Some camera hub firmware lists a camera with the MAC address of the hub,
    and the hub answers the identity read of the camera with that address
    too, while the camera reached directly reports its own.
    """
    hub_mac = hub.identity["mac"]
    hub.relist(HUB_CAMERA_ID, mac=hub_mac)
    relayed = FakeDevice.load(HUB_FIXTURE).children[HUB_CAMERA_ID]
    relayed.set(
        "getDeviceInfo",
        relayed.responses["getDeviceInfo"]
        | {"device_info": {"basic_info": relayed.identity | {"mac": hub_mac}}},
    )
    hub.children[HUB_CAMERA_ID] = relayed


def _mac(device: FakeDevice) -> str:
    """Return the MAC address of a simulated device, as an entry stores it."""
    return format_mac(identity(device)["mac"])


def _name(device: FakeDevice) -> str:
    """Return the name a simulated device was given in the Tapo app.

    A device of the SMART dialect tells it Base64 encoded.
    """
    info = identity(device)
    return info.get("device_alias") or b64decode(info["nickname"]).decode()


def _account(device: FakeDevice) -> dict[str, str]:
    """Return what the login form of a simulated device is submitted with.

    A device of the SMART dialect takes the e-mail address and the password of
    the TP-Link account, any other one the password alone.
    """
    return (
        {CONF_USERNAME: ACCOUNT} if device.dialect is TapoKasaDialect.SMART else {}
    ) | {CONF_PASSWORD: PASSWORD}


def _announced(device: FakeDevice, description: dict[str, Any]) -> dict[str, Any]:
    """Return what a simulated device announces over UDP."""
    info = identity(device)
    return description | {
        "mac": info["mac"],
        "device_model": info.get("device_model") or info["model"],
    }


def _announce(
    discovery: DiscoveryWire,
    device: FakeDevice,
    description: dict[str, Any] | None = None,
) -> None:
    """Make a simulated device answer the discovery datagram as its fixture tells.

    A device whose fixture holds no answer announces the description given,
    under its own MAC address and model, and stays silent without one: it is
    then identified over HTTP.
    """
    if device.discovery is not None:
        discovery.result = device.discovery["result"]
    elif description is not None:
        discovery.result = _announced(device, description)


def _announcement(device: FakeDevice, hostname: str = "c225_00c225") -> DhcpServiceInfo:
    """Return the DHCP announcement of a simulated device."""
    return DhcpServiceInfo(
        ip=HOST,
        hostname=hostname,
        macaddress=identity(device)["mac"].replace("-", "").lower(),
    )


def _found(device: FakeDevice, host: str = HOST, **name: str) -> dict[str, str]:
    """Return the data the search of a hub entry starts a flow with for a device.

    The search names a device after its name in Home Assistant or the model
    it announced, given as the name, and leaves the name out otherwise.
    """
    return {CONF_HOST: host, CONF_MAC: _mac(device)} | name


def _discovered(source: str, mac: str) -> DhcpServiceInfo | dict[str, str]:
    """Return what a source of discovery tells of a device at HOST with a MAC address."""
    return (
        DhcpServiceInfo(
            ip=HOST, hostname="c225_00c225", macaddress=mac.replace(":", "")
        )
        if source == SOURCE_DHCP
        else {CONF_HOST: HOST, CONF_MAC: mac, CONF_NAME: "C225"}
    )


def _placeholders(result: ConfigFlowResult) -> set[str]:
    """Return the placeholders the English description of a step of a form uses."""
    return {
        field
        for _, field, _, _ in Formatter().parse(
            STRINGS["config"]["step"][result["step_id"]]["description"]
        )
        if field
    }


def _camera_data(device: FakeDevice, **overrides: Any) -> dict[str, Any]:
    """Return the entry data of a simulated camera that takes the secure login."""
    return entry_data(device, TapoKasaEncryption.PASSTHROUGH, **overrides)


def _digests(camera: PassthroughWire) -> int:
    """Return the number of logins in which the camera received a password."""
    return sum("digest_passwd" in login for login in camera.logins)


def _unreachable(
    aioclient_mock: AiohttpClientMocker, answers: Mapping[str, dict[str, Any]]
) -> None:
    """Make OTHER_HOST answer the identification requests over HTTP as told.

    The other requests find their port closed, on plain HTTP as on HTTPS.
    """
    for url, answer in answers.items():
        aioclient_mock.post(url, **answer)
    aioclient_mock.post(
        re.compile(rf"^https?://{re.escape(OTHER_HOST)}(?:[:/]|$)"),
        exc=ClientConnectionError(),
    )


def _update(
    hass: HomeAssistant, entry: MockConfigEntry, **changes: Any
) -> MockConfigEntry:
    """Add a config entry to Home Assistant with its data changed; return it."""
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data=entry.data | changes)
    return entry


@pytest.mark.parametrize(
    ("fixture_name", "account", "stored"),
    [
        pytest.param(
            "camera_c225",
            STREAM_ACCOUNT | {CONF_STREAM_USERNAME: " viewer "},
            STREAM_ACCOUNT,
            id="camera_with_camera_account",
        ),
        pytest.param("camera_c225", {}, {}, id="camera_without_camera_account"),
        pytest.param("doorbell_d225", STREAM_ACCOUNT, STREAM_ACCOUNT, id="doorbell"),
        pytest.param(HUB_FIXTURE, None, {}, id="hub"),
    ],
)
async def test_user_flow_camera_dialect(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    stream_check: AsyncMock,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    account: dict[str, str] | None,
    stored: dict[str, str],
) -> None:
    """Test a device identified over HTTP, logged in to as administrator.

    A mains powered camera or doorbell is asked for its camera account,
    which is checked on its standard definition stream, and a hub is not.
    """
    result = await _async_start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await _async_identify(hass, result, {CONF_HOST: HOST})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud_password"
    assert result["description_placeholders"] == {"host": HOST}
    assert _digests(camera_wire) == 0

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert _digests(camera_wire) == 1
    assert camera_wire.logins[-1]["username"] == "admin"
    if account is not None:
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "stream"
        assert result["description_placeholders"] == {"host": HOST}
        result = await _async_submit(hass, result, account)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == identity(fake_device)["device_alias"]
    assert result["data"] == _camera_data(fake_device, **stored)
    assert result["result"].unique_id == _mac(fake_device)
    assert len(mock_setup_entry.mock_calls) == 1
    if stored:
        stream_check.assert_awaited_once_with(hass, STREAM_URL)
    else:
        stream_check.assert_not_awaited()


@pytest.mark.parametrize("fixture_name", ["chime_d100c"])
async def test_user_flow_klap(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    wire: Wire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test a KLAP device identified over UDP, logged in to with the TP-Link account."""
    discovery.result = _announced(fake_device, CHIME)
    result = await _async_start(hass)

    result = await _async_identify(hass, result, {CONF_HOST: HOST, CONF_PORT: 80})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "account"
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_USERNAME) == ""

    result = await _async_submit(
        hass, result, {CONF_USERNAME: ACCOUNT, CONF_PASSWORD: PASSWORD}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Hallway chime"
    assert result["data"] == entry_data(fake_device, TapoKasaEncryption.KLAP)
    assert result["result"].unique_id == _mac(fake_device)
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize("fixture_name", HUBS)
async def test_user_flow_hub(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    stream_check: AsyncMock,
    wire: Wire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    encryption: TapoKasaEncryption,
) -> None:
    """Test a hub set up from its address, whatever its dialect and login scheme.

    A hub that answers the discovery datagram is identified over UDP, any
    other one over HTTP. A sensor hub logs in with the TP-Link account, the
    infrared one included, a camera hub as administrator, and neither is
    asked for a camera account. The devices paired with the hub get no entry
    of their own. The entry the other tests set up for the hub is the one
    the flow creates.
    """
    _announce(discovery, fake_device)
    smart = fake_device.dialect is TapoKasaDialect.SMART
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == ("account" if smart else "cloud_password")
    assert result["description_placeholders"] == {"host": HOST}

    result = await _async_submit(hass, result, _account(fake_device))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == _name(fake_device)
    assert result["data"] == entry_data(fake_device, encryption)
    assert result["result"].unique_id == _mac(fake_device)
    default = config_entry_of(fake_device, encryption)
    assert (result["title"], result["result"].unique_id, result["data"]) == (
        default.title,
        default.unique_id,
        default.data,
    )
    # A sensor hub takes the time itself, which its options set; a camera hub
    # takes it through ONVIF only, without a stream to offer it.
    assert result["result"].supports_options is smart
    assert [entry.unique_id for entry in hass.config_entries.async_entries(DOMAIN)] == [
        _mac(fake_device)
    ]
    assert len(mock_setup_entry.mock_calls) == 1
    stream_check.assert_not_awaited()


@pytest.mark.parametrize("fixture_name", ["hub_h500", HUB_FIXTURE, "hub_h100"])
@pytest.mark.usefixtures("wire")
async def test_user_flow_hub_without_any_list(
    hass: HomeAssistant, fake_device: FakeDevice, discovery: DiscoveryWire
) -> None:
    """Test a hub set up while it answers both child reads with their counters alone.

    The login reads the child list, which tells nothing of the devices the
    hub pairs, and the entry is created all the same.
    """
    for method in (
        CHILD_LIST[fake_device.dialect],
        COMPONENT_LIST[fake_device.dialect],
    ):
        fake_device.set(method, {"start_index": 0, "sum": 0})
    _announce(discovery, fake_device)
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})

    result = await _async_submit(hass, result, _account(fake_device))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == _name(fake_device)
    assert fake_device.requests(CHILD_LIST[fake_device.dialect])


@pytest.mark.parametrize(
    ("fixture_name", "login_version"),
    [
        pytest.param("hub_h100", 2, id="key_exchange"),
        pytest.param("hub_h100_klap", None, id="klap"),
        pytest.param("hub_h100_tpap", None, id="spake2p"),
        pytest.param("hub_kh100", 2, id="kasa_key_exchange"),
    ],
)
async def test_user_flow_sensor_hub_over_http(
    hass: HomeAssistant,
    wire: Wire,
    fake_device: FakeDevice,
    encryption: TapoKasaEncryption,
    login_version: int | None,
) -> None:
    """Test a sensor hub that stays silent over UDP, identified over HTTP.

    Its login scheme is told by the requests that need no credential. The
    key exchange of older firmware takes the login generation of the firmware
    of that scheme still in use; KLAP and the SPAKE2+ login leave it to the
    handshake. Its MAC address, which HTTP does not reveal, is read at login.
    """
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    assert result["step_id"] == "account"

    result = await _async_submit(hass, result, _account(fake_device))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = entry_data(fake_device, encryption)
    assert result["data"] == data | {
        CONF_CONNECTION: data[CONF_CONNECTION] | {"login_version": login_version}
    }
    assert result["result"].unique_id == _mac(fake_device)


@pytest.mark.parametrize("fixture_name", ["hub_h100_klap"])
async def test_hub_moved_to_spake_at_login(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test a hub announced on KLAP whose firmware moved to the SPAKE2+ login.

    The firmware answers the first exchange of the KLAP handshake with a web
    page, which stands for the SPAKE2+ login: the login is tried once more
    with that scheme. While the hub does not offer it either, the form tells
    that the device moved to another login scheme; once it does, the entry
    stores that scheme, at the login generation known of the hub.
    """
    _announce(discovery, fake_device)
    tpap = TpapWire(
        aioclient_mock,
        fake_device,
        host=TPAP_HOST,
        password=PASSWORD,
        dialect=TapoKasaDialect.SMART,
        username=ACCOUNT,
    )
    spake_ready = False

    async def firmware(method: str, url: URL, data: bytes) -> AiohttpClientMockResponse:
        """Answer KLAP with a page, and let the TPAP fake answer the rest once ready."""
        if url.path == f"/app/{HANDSHAKE1}":
            return AiohttpClientMockResponse(method, url, response=HTML_PAGE)
        if spake_ready:
            response: AiohttpClientMockResponse = await aioclient_mock.match_request(
                method, url.with_host(TPAP_HOST), data=data
            )
            return response
        return AiohttpClientMockResponse(method, url, json=NO_SPAKE)

    aioclient_mock.post(
        re.compile(rf"^http://{re.escape(HOST)}(?::80)?(?:/|$)"), side_effect=firmware
    )
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    assert result["step_id"] == "account"

    result = await _async_submit(hass, result, _account(fake_device))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "account"
    assert result["errors"] == {"base": "login_scheme"}
    assert tpap.logins == 0

    spake_ready = True
    result = await _async_submit(hass, result, _account(fake_device))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == entry_data(fake_device, TapoKasaEncryption.TPAP)
    assert result["result"].unique_id == _mac(fake_device)
    assert tpap.logins == 1


@pytest.mark.parametrize("fixture_name", ["chime_d100c", "hub_h100_klap", "hub_h110"])
@pytest.mark.parametrize(
    ("exchange", "status", "error"),
    [
        pytest.param(
            HANDSHAKE1,
            HTTPStatus.FORBIDDEN,
            "third_party_compatibility",
            id="first_exchange_forbidden",
        ),
        pytest.param(
            HANDSHAKE2,
            HTTPStatus.FORBIDDEN,
            "third_party_compatibility",
            id="second_exchange_forbidden",
        ),
        pytest.param(
            HANDSHAKE1,
            HTTPStatus.INTERNAL_SERVER_ERROR,
            "cannot_connect",
            id="first_exchange_failed",
        ),
    ],
)
async def test_klap_handshake_refused(
    hass: HomeAssistant,
    wire: Wire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    exchange: str,
    status: HTTPStatus,
    error: str,
) -> None:
    """Test a KLAP device that refuses the handshake whatever the account.

    The forbidden status is how a device whose third-party compatibility is
    off turns local applications away, which the form names so that the
    setting can be turned off and on again; any other status keeps the
    generic error. The submission logs in once, the e-mail address is offered
    back, and the device is set up once it lets the client in.
    """
    assert isinstance(wire, KlapWire)
    _announce(discovery, fake_device, CHIME)
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    wire.fail(exchange, status)

    result = await _async_submit(hass, result, _account(fake_device))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "account"
    assert result["errors"] == {"base": error}
    assert result["description_placeholders"] == {"host": HOST}
    assert wire.names().count(HANDSHAKE1) == 1
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_USERNAME) == (
        ACCOUNT
    )

    result = await _async_submit(hass, result, _account(fake_device))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == entry_data(fake_device, TapoKasaEncryption.KLAP)


async def test_camera_turning_the_client_away(
    hass: HomeAssistant,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test a camera that refuses every login request as missing parameters.

    It refuses the registration of the SPAKE2+ login that way as well, and
    offers nothing to the discover request. Identified over HTTP, it takes
    the usual settings of that login, as firmware that only speaks it
    answers the same way, and its third-party compatibility setting is
    reported at its login; identified over UDP as well, after the scheme it
    names was tried. No proof and no password is sent before it lets the
    client in, and the camera identified over UDP is set up once it does.
    """
    camera_wire.turned_away = True
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    assert result["step_id"] == "cloud_password"
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud_password"
    assert result["errors"] == {"base": "third_party_compatibility"}
    assert camera_wire.logins[-1]["sub_method"] == "pake_register"
    hass.config_entries.flow.async_abort(result["flow_id"])

    discovery.result = _announced(fake_device, CAMERA)
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    assert result["step_id"] == "cloud_password"
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud_password"
    assert result["errors"] == {"base": "third_party_compatibility"}
    assert camera_wire.logins[-1]["sub_method"] == "pake_register"
    assert _digests(camera_wire) == 0
    assert "pake_share" not in {login.get("sub_method") for login in camera_wire.logins}

    camera_wire.turned_away = False
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["step_id"] == "stream"
    assert _digests(camera_wire) == 1


async def test_title_without_device_name(
    hass: HomeAssistant, camera_wire: PassthroughWire, fake_device: FakeDevice
) -> None:
    """Test that a device that tells neither its name nor its model is named by host."""
    identity(fake_device).update(device_alias="", device_model="")
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})

    result = await _async_submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOST


async def test_invalid_host(hass: HomeAssistant, camera_wire: PassthroughWire) -> None:
    """Test that an address that is no host is refused before anything is sent."""
    result = await _async_start(hass)

    result = await _async_submit(hass, result, {CONF_HOST: "not a host!"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    assert camera_wire.logins == []

    result = await _async_identify(hass, result, {CONF_HOST: HOST})
    assert result["step_id"] == "cloud_password"


@pytest.mark.parametrize(("answers", "error", "placeholders"), IDENTIFICATION_FAILURES)
async def test_identification_failure(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    camera_wire: PassthroughWire,
    answers: dict[str, dict[str, Any]],
    error: str,
    placeholders: dict[str, str],
) -> None:
    """Test that a failed identification shows its error on the address form.

    Suspended logins come with the minutes left, and a device whose
    third-party compatibility turns local applications away is told before
    any account is asked for. Nothing of the failure is left once another
    address is identified.
    """
    _unreachable(aioclient_mock, answers)
    result = await _async_start(hass)

    result = await _async_identify(hass, result, {CONF_HOST: OTHER_HOST})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    assert result["description_placeholders"] == placeholders
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST)
        == OTHER_HOST
    )

    result = await _async_identify(hass, result, {CONF_HOST: HOST})
    assert result["step_id"] == "cloud_password"
    assert result["description_placeholders"] == {"host": HOST}
    assert _digests(camera_wire) == 0


def _client_failures(cls: type[TapoKasaError]) -> set[type[TapoKasaError]]:
    """Return a failure class of the client and every class derived from it."""
    return {cls}.union(
        *(
            _client_failures(subclass)
            for subclass in cls.__subclasses__()
            if subclass.__module__.startswith(f"custom_components.{DOMAIN}.")
        )
    )


def test_every_client_failure_has_its_key() -> None:
    """Test that the key of every failure class of the client is stated below.

    A failure class added to the client must be given its key on purpose,
    instead of falling through to the generic one unnoticed.
    """
    assert {type(param.values[0]) for param in FAILURE_KEYS} == _client_failures(
        TapoKasaError
    )


@pytest.mark.parametrize(
    ("err", "identification", "login", "placeholders"), FAILURE_KEYS
)
def test_client_failure_keys(
    err: TapoKasaError, identification: str, login: str, placeholders: dict[str, str]
) -> None:
    """Test the key a failure of the client gives on a form, and its placeholders.

    Every key is worded as a form error, and the keys of the identification
    as reasons to drop a device announced on the network as well. A scheme
    announced at login tells a device that moved to another login scheme,
    whereas during the identification it names a scheme the client does not
    drive. The identification opens no session, so that no other login
    crosses one of its own.
    """
    flow = config_flow.TapoKasaConfigFlow()
    for at_login, key in ((False, identification), (True, login)):
        assert flow._error(err, login=at_login) == key
        assert flow._error_placeholders == placeholders
        assert key in STRINGS["config"]["error"]
    assert identification in STRINGS["config"]["abort"]


@pytest.mark.parametrize("fixture_name", ["chime_d100c"])
async def test_undriven_scheme(
    hass: HomeAssistant,
    wire: Wire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test that a device that announces a login scheme the client does not speak is refused.

    It is told as a device that is not supported, before any account is asked
    for, and never as one that moved to another login scheme.
    """
    discovery.result = _announced(fake_device, CHIME) | {
        "mgt_encrypt_schm": CHIME["mgt_encrypt_schm"] | {"encrypt_type": "OTHER"}
    }

    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "unsupported_device"}
    assert isinstance(wire, KlapWire)
    assert wire.exchanges == []


@pytest.mark.parametrize("fixture_name", ["chime_d100c"])
@pytest.mark.parametrize(
    "announced",
    [CHIME, CHIME_SPAKE | {"tpap": CHIME_SPAKE["tpap"] | {"dac": 1, "noc": 1}}],
    ids=["klap", "spake_with_certificates"],
)
async def test_undriven_family(
    hass: HomeAssistant,
    wire: Wire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: dict[str, Any],
) -> None:
    """Test that a family the client does not drive is refused before any login.

    The certificates a plug announces it holds for the SPAKE2+ login make no
    difference: its family alone turns it down.
    """
    discovery.result = _announced(fake_device, announced) | {
        "device_type": "SMART.TAPOPLUG"
    }

    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "unsupported_device"}
    assert isinstance(wire, KlapWire)
    assert wire.exchanges == []


@pytest.mark.parametrize("fixture_name", ["chime_d100c"])
@pytest.mark.parametrize("source", [SOURCE_DHCP, SOURCE_INTEGRATION_DISCOVERY])
async def test_discovered_undriven_family(
    hass: HomeAssistant,
    wire: Wire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    source: str,
) -> None:
    """Test that a discovered TP-Link device of a family the client does not drive is dropped.

    Its host name may match the one of a supported model, and the search of
    a hub entry may name it after another model: the identification turns
    it down before anything is logged in to, so no failed login counts
    towards a lockout of the device.
    """
    discovery.result = _announced(fake_device, CHIME) | {
        "device_type": "SMART.TAPOPLUG"
    }

    result = await _async_start(
        hass,
        source,
        _announcement(fake_device, "h100_00d10c")
        if source == SOURCE_DHCP
        else _found(fake_device, name="H100"),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_device"
    assert isinstance(wire, KlapWire)
    assert wire.exchanges == []


@pytest.mark.parametrize(
    ("password", "blocked", "failure", "error", "placeholders"),
    [
        pytest.param("wrong-password", 0, None, "invalid_auth", {}, id="invalid_auth"),
        pytest.param(
            PASSWORD,
            SUSPENSION,
            None,
            "account_locked",
            {"minutes": "29"},
            id="account_locked",
        ),
        pytest.param(
            PASSWORD,
            0,
            ClientConnectionError(),
            "cannot_connect",
            {},
            id="cannot_connect",
        ),
    ],
)
async def test_cloud_password_failure(
    hass: HomeAssistant,
    login_clock: MagicMock,
    camera_wire: PassthroughWire,
    password: str,
    blocked: int,
    failure: Exception | None,
    error: str,
    placeholders: dict[str, str],
) -> None:
    """Test that a failed login shows its error, then that the step recovers.

    Each submission logs in once at most, and the password is never offered
    back. While the logins of the device are suspended, a submission sends
    nothing to the device.
    """
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    camera_wire.blocked = blocked
    if failure is not None:
        # The flow logs in once per submission, even when the connection breaks.
        camera_wire.fail_login(failure)

    result = await _async_submit(hass, result, {CONF_PASSWORD: password})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud_password"
    assert result["errors"] == {"base": error}
    assert result["description_placeholders"] == {"host": HOST} | placeholders
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_PASSWORD) is None
    )
    assert _digests(camera_wire) <= 1

    camera_wire.blocked = 0
    if blocked:
        logins = len(camera_wire.logins)
        result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
        assert result["errors"] == {"base": "account_locked"}
        assert len(camera_wire.logins) == logins
        login_clock.return_value += blocked
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["step_id"] == "stream"
    assert result["description_placeholders"] == {"host": HOST}


@pytest.mark.parametrize("step", WireStep)
async def test_cloud_password_login_crossed(
    hass: HomeAssistant, camera_wire: PassthroughWire, step: WireStep
) -> None:
    """Test a login another client crosses, then the same password sent again.

    The form tells that the password is not in question, and nothing keeps
    the next submission from logging in.
    """
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    camera_wire.cross(step)

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud_password"
    assert result["errors"] == {"base": "login_crossed"}
    assert result["description_placeholders"] == {"host": HOST}
    assert camera_wire.granted == 0

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["step_id"] == "stream"
    assert camera_wire.granted == 1


@pytest.mark.parametrize(
    "refusal",
    [
        pytest.param({"error_code": -40404}, id="camera"),
        pytest.param({"error_code": -40401, "data": {"code": -2101}}, id="attempts"),
    ],
)
async def test_cloud_password_lockout_of_unknown_length(
    hass: HomeAssistant,
    login_clock: MagicMock,
    caplog: pytest.LogCaptureFixture,
    camera_wire: PassthroughWire,
    refusal: dict[str, Any],
) -> None:
    """Test a device that suspends its logins without telling for how long.

    The flow shows the delay after which the integration tries the device
    again, and no login of a later submission reaches the device before that
    delay, which the log tells once. The step recovers once it has passed.
    """
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    camera_wire.fail_login((HTTPStatus.OK, refusal))
    logins = len(camera_wire.logins) + 1

    for _ in range(2):
        result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
        assert result["step_id"] == "cloud_password"
        assert result["errors"] == {"base": "account_locked"}
        assert result["description_placeholders"] == {"host": HOST, "minutes": "30"}
    assert len(camera_wire.logins) == logins
    assert (
        sum(
            "without telling for how long" in record.message
            for record in caplog.records
        )
        == 1
    )

    login_clock.return_value += LOCKOUT_DELAY - 1
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["description_placeholders"] == {"host": HOST, "minutes": "1"}
    assert len(camera_wire.logins) == logins

    login_clock.return_value += 1
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["step_id"] == "stream"


@pytest.mark.parametrize("fixture_name", ["chime_d100c"])
@pytest.mark.parametrize(
    ("password", "device_type", "error"),
    [
        pytest.param("wrong-password", None, "invalid_auth", id="invalid_auth"),
        pytest.param(
            PASSWORD, "SMART.TAPOPLUG", "unsupported_device", id="unsupported_device"
        ),
    ],
)
async def test_account_failure(
    hass: HomeAssistant,
    wire: Wire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    password: str,
    device_type: str | None,
    error: str,
) -> None:
    """Test that a refused account or an undriven family shows its error, then recovers.

    The e-mail address typed is offered back, the password never.
    """
    discovery.result = _announced(fake_device, CHIME)
    family = (info := identity(fake_device))["type"]
    info["type"] = device_type or family
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})

    result = await _async_submit(
        hass, result, {CONF_USERNAME: ACCOUNT, CONF_PASSWORD: password}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "account"
    assert result["errors"] == {"base": error}
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_USERNAME) == ACCOUNT
    assert get_schema_suggested_value(schema, CONF_PASSWORD) is None

    info["type"] = family
    result = await _async_submit(
        hass, result, {CONF_USERNAME: ACCOUNT, CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_login_scheme_announced_at_login(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test a camera that announces the SPAKE2+ login when it is logged in to.

    It refuses the login as missing parameters. While its discover answer
    offers nothing, its third-party compatibility turns local applications
    away, which the form tells. Once it offers the SPAKE2+ login, the login is
    tried once more with that scheme, and the entry stores it. A form that is
    submitted logs in once with that scheme as well: a session the device
    drops at once is a failure, not another login.
    """
    discovery.result = _announced(fake_device, CAMERA)
    tpap = TpapWire(aioclient_mock, fake_device, host=TPAP_HOST, password=PASSWORD)
    spake_ready = False

    async def firmware(method: str, url: URL, data: bytes) -> AiohttpClientMockResponse:
        """Refuse the camera login, and let the TPAP fake answer the SPAKE2+ one."""
        if spake_ready and (
            url.path.startswith("/stok=") or "sub_method" in loads(data)["params"]
        ):
            response: AiohttpClientMockResponse = await aioclient_mock.match_request(
                method, url.with_host(TPAP_HOST), data=data
            )
            return response
        return AiohttpClientMockResponse(
            method, url, json={"error_code": MISSING_PARAMS}
        )

    aioclient_mock.post(
        re.compile(rf"^https://{re.escape(HOST)}(?::443)?(?:/|$)"), side_effect=firmware
    )
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    assert result["step_id"] == "cloud_password"

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "third_party_compatibility"}
    assert tpap.logins == 0

    spake_ready = True
    tpap.script(FRAME, Status(status=HTTPStatus.UNAUTHORIZED))
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert tpap.logins == 1

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["step_id"] == "stream"
    assert tpap.logins == 2

    result = await _async_submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == _camera_data(fake_device) | {
        CONF_CONNECTION: _camera_data(fake_device)[CONF_CONNECTION]
        | {"encryption": TapoKasaEncryption.TPAP}
    }
    assert result["result"].unique_id == _mac(fake_device)


@pytest.mark.parametrize("announced", [False, True], ids=["over_http", "over_udp"])
@UNUSABLE_MACS
async def test_device_without_mac_address(
    hass: HomeAssistant,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: bool,
    reported: str,
) -> None:
    """Test that a device that tells no usable MAC address anywhere cannot be added.

    An address that any device may report tells it from no other one, neither
    from its identification nor at login.
    """
    mac = (info := identity(fake_device))["mac"]
    info["mac"] = reported
    if announced:
        discovery.result = _announced(fake_device, CAMERA)
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unsupported_device"}

    info["mac"] = mac
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["step_id"] == "stream"


@pytest.mark.parametrize(
    ("announced", "host", "unique_id", "digests"),
    [
        pytest.param(True, FORMER_HOST, None, 0, id="mac_announced"),
        pytest.param(False, HOST, OTHER_MAC, 0, id="same_address"),
        pytest.param(False, FORMER_HOST, None, 1, id="mac_read_at_login"),
    ],
)
async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: bool,
    host: str,
    unique_id: str | None,
    digests: int,
) -> None:
    """Test that a device that has an entry is not added twice.

    It is recognised by the MAC address the identification revealed, by
    its address otherwise, and as a last resort by the MAC address read at
    login, the only case in which it is logged in to. The entry follows the
    device to the address typed.
    """
    if announced:
        discovery.result = _announced(fake_device, CAMERA)
    entry = _update(hass, mock_config_entry, host=host)
    hass.config_entries.async_update_entry(
        entry, unique_id=unique_id or entry.unique_id
    )
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    if digests:
        result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST
    assert _digests(camera_wire) == digests


@pytest.mark.parametrize("announced", [False, True], ids=["over_http", "over_udp"])
async def test_user_flow_forwarded_port(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: bool,
) -> None:
    """Test a camera reached through a forwarded port, the one the user types.

    The camera is identified and logged in to there, and its entry stores the
    port, whatever port the camera announces.
    """
    camera = PassthroughWire(aioclient_mock, fake_device, port=FORWARDED_PORT)
    if announced:
        discovery.result = _announced(fake_device, CAMERA)
    result = await _async_identify(
        hass,
        await _async_start(hass),
        {CONF_HOST: HOST, CONF_PORT: FORWARDED_PORT},
    )
    assert result["step_id"] == "cloud_password"

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    result = await _async_submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CONNECTION][CONF_PORT] == FORWARDED_PORT
    assert _digests(camera) == 1


@pytest.mark.parametrize(
    ("port", "added"),
    [
        pytest.param(FORWARDED_PORT + 1, True, id="another_port"),
        pytest.param(FORWARDED_PORT, False, id="same_port"),
    ],
)
async def test_devices_behind_one_address(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    port: int,
    added: bool,
) -> None:
    """Test a device identified without MAC address at the address of an entry.

    A router may forward a port of its own to each device: the entry stands
    for the device only when it is reached on the same port, and another
    device is added beside it.
    """
    aioclient_mock.clear_requests()
    camera = PassthroughWire(aioclient_mock, fake_device, port=FORWARDED_PORT)
    entry = _update(
        hass,
        mock_config_entry,
        **OTHER_IDENTITY,
        connection=mock_config_entry.data[CONF_CONNECTION] | {CONF_PORT: port},
    )
    hass.config_entries.async_update_entry(entry, unique_id=OTHER_MAC)
    result = await _async_identify(
        hass,
        await _async_start(hass),
        {CONF_HOST: HOST, CONF_PORT: FORWARDED_PORT},
    )

    if added:
        assert result["step_id"] == "cloud_password"
        result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
        result = await _async_submit(hass, result, {})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["result"].unique_id == _mac(fake_device)
    else:
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
        assert _digests(camera) == 0
    assert entry.data[CONF_CONNECTION][CONF_PORT] == port


@pytest.mark.parametrize("source", [SOURCE_USER, SOURCE_DHCP])
async def test_new_device_at_address_of_another_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    source: str,
) -> None:
    """Test that a device told by its MAC address is not taken for another entry.

    The address of an entry may have been given to another device since.
    """
    discovery.result = _announced(fake_device, CAMERA)
    entry = _update(hass, mock_config_entry, **OTHER_IDENTITY)
    hass.config_entries.async_update_entry(entry, unique_id=OTHER_MAC)
    result = await _async_reach_login(hass, source, _mac(fake_device))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud_password"

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    result = await _async_submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == _mac(fake_device)
    assert entry.data[CONF_HOST] == HOST


@pytest.mark.parametrize(
    "source", [SOURCE_USER, SOURCE_DHCP, SOURCE_INTEGRATION_DISCOVERY]
)
@pytest.mark.parametrize("unique_id", [OTHER_MAC, "00:00:00:00:00:00"])
@pytest.mark.parametrize(
    "announced_mac",
    [None, "00-00-00-00-00-00", "00-00-5E-00-53-01"],
    ids=["silent", "announces_zeros", "announces_its_own"],
)
@pytest.mark.parametrize(
    "reported",
    ["", "00-00-00-00-00-00", "00-00-5E-00-53-01"],
    ids=["reports_none", "reports_zeros", "reports_its_own"],
)
async def test_moved_device_of_an_entry_told_by_its_identifier(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    source: str,
    unique_id: str,
    announced_mac: str | None,
    reported: str,
) -> None:
    """Test a device at a new address whose entry has another MAC address than it tells.

    Nothing the device announces leads to its entry, which is only told by the
    identifier read at login: it follows the device to its host, and no other
    entry is added. An answer to the search of a hub leaves the host of an
    entry that does not wait for its device as it is.
    """
    if announced_mac is not None:
        discovery.result = _announced(fake_device, CAMERA) | {"mac": announced_mac}
    identity(fake_device)["mac"] = reported
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    hass.config_entries.async_update_entry(entry, unique_id=unique_id)
    result = await _async_reach_login(hass, source, "00:00:5e:00:53:01")
    assert result["step_id"] == "cloud_password"

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert (entry.unique_id, entry.data[CONF_HOST]) == (
        unique_id,
        FORMER_HOST if source == SOURCE_INTEGRATION_DISCOVERY else HOST,
    )


@pytest.mark.parametrize(
    ("announced", "hostname", "name"),
    [
        pytest.param(True, "c225_00c225", "C225", id="identified_over_udp"),
        pytest.param(False, "c225w_00c225", "C225W", id="identified_over_http"),
    ],
)
async def test_dhcp_new_device(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: bool,
    hostname: str,
    name: str,
) -> None:
    """Test that a device announced on the network is offered, then set up.

    The device is named by the model the identification revealed, otherwise
    by the model its host name starts with, without the end of its MAC
    address that follows. The entry takes the MAC address announced when the
    identification revealed none.
    """
    if announced:
        discovery.result = _announced(fake_device, CAMERA)
    result = await _async_start(
        hass,
        SOURCE_DHCP,
        _announcement(fake_device, hostname),
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"name": name, "host": HOST}
    assert _digests(camera_wire) == 0

    result = await _async_submit(hass, result, {})
    assert result["step_id"] == "cloud_password"
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    result = await _async_submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == _camera_data(fake_device)
    assert result["result"].unique_id == _mac(fake_device)
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    "hostname",
    [
        pytest.param("c225[log-in](http://192.0.2.71)_00c225", id="link"),
        pytest.param("c225![x](http://192.0.2.71/x.png)_00c225", id="image"),
        pytest.param("c225 http://192.0.2.71/login_00c225", id="address"),
        pytest.param("_00c225", id="empty"),
    ],
)
async def test_dhcp_host_name_that_reads_as_no_model(
    hass: HomeAssistant,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    hostname: str,
) -> None:
    """Test that a host name that does not start with a model never names the device.

    Any host chooses its own name, and the forms render the name of a device
    as Markdown: it is offered under its manufacturer instead.
    """
    result = await _async_start(hass, SOURCE_DHCP, _announcement(fake_device, hostname))

    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"name": MANUFACTURER, "host": HOST}


@pytest.mark.parametrize(
    ("announced", "exposed"),
    [
        pytest.param(
            CAMERA | {"encrypt_type": ["1", "2"]}, True, id="older_generation"
        ),
        pytest.param(CAMERA | {"encrypt_type": None}, True, id="unknown_generation"),
        pytest.param(CAMERA, False, id="secure_generation"),
        pytest.param(CAMERA_SPAKE, False, id="spake2p"),
    ],
)
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(SOURCE_USER, id="user"),
        pytest.param(SOURCE_DHCP, id="dhcp"),
        pytest.param(SOURCE_INTEGRATION_DISCOVERY, id="search_of_a_hub"),
    ],
)
async def test_older_login_told_before_the_password(
    hass: HomeAssistant,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: dict[str, Any],
    exposed: bool,
    source: str,
) -> None:
    """Test that a discovered device whose login exposes the password is asked about twice.

    Nothing tells that the host is the device but the user, who is shown its
    address before the password is asked for. The user who typed the address
    is asked nothing more, and neither is the one offered a device that
    proves that it knows the password first.
    """
    discovery.result = _announced(fake_device, announced)
    if source == SOURCE_USER:
        result = await _async_identify(
            hass, await _async_start(hass), {CONF_HOST: HOST}
        )
    else:
        result = await _async_start(
            hass,
            source,
            _announcement(fake_device)
            if source == SOURCE_DHCP
            else _found(fake_device, name="C225"),
        )
        assert result["step_id"] == "discovery_confirm"
        result = await _async_submit(hass, result, {})

    if exposed and source != SOURCE_USER:
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "older_login"
        assert result["description_placeholders"] == {"name": "C225", "host": HOST}
        assert _placeholders(result) == {"name", "host"}
        result = await _async_submit(hass, result, {})
    assert result["step_id"] == "cloud_password"
    assert camera_wire.logins == []


async def test_login_generation_beyond_64_bits(
    hass: HomeAssistant,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test that the entry of a device that announces a huge login generation is stored.

    Home Assistant writes the entries of every integration in one file, with
    integers of at most 64 bits: one it cannot write would keep all of them
    from being saved.
    """
    discovery.result = _announced(fake_device, CAMERA) | {
        "mgt_encrypt_schm": CAMERA["mgt_encrypt_schm"] | {"lv": 10**30}
    }
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    result = await _async_submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == _camera_data(fake_device)
    assert result["result"].as_storage_fragment


@pytest.mark.parametrize(
    ("fixture_name", "hostname", "name", "steps"),
    [
        pytest.param(
            "hub_h100", "h100", "H100", ["older_login", "account"], id="sensor_hub"
        ),
        pytest.param(
            "hub_h100_tpap", "h100_00a102", "H100", ["account"], id="spake2p_sensor_hub"
        ),
        pytest.param(
            "hub_h110", "h110_00a400", "H110", ["account"], id="infrared_sensor_hub"
        ),
        pytest.param(
            "hub_kh100_klap", "kh100", "KH100", ["account"], id="kasa_sensor_hub"
        ),
        pytest.param(
            "hub_h200_sensors",
            "h200_00a201",
            "H200",
            ["cloud_password"],
            id="camera_hub",
        ),
        pytest.param(
            "hub_h500",
            "h500_00a500",
            "H500",
            ["cloud_password"],
            id="storage_camera_hub",
        ),
        pytest.param(
            "doorbell_d225",
            "td21_00d225",
            "TD21",
            ["cloud_password", "stream"],
            id="td_doorbell",
        ),
    ],
)
async def test_dhcp_new_hub_or_doorbell(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    wire: Wire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    encryption: TapoKasaEncryption,
    hostname: str,
    name: str,
    steps: list[str],
) -> None:
    """Test that a hub or a doorbell announced on the network is offered, then set up.

    The device answers the discovery datagram when its fixture tells so and
    is named by its model; otherwise it is identified over HTTP and named by
    the start of its host name. A hub whose login hands the password over is
    asked about once more, and a doorbell is asked for its camera account at
    the end, which a hub is not.
    """
    _announce(discovery, fake_device)
    result = await _async_start(hass, SOURCE_DHCP, _announcement(fake_device, hostname))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"name": name, "host": HOST}

    result = await _async_submit(hass, result, {})
    for step in steps:
        assert result["step_id"] == step
        result = await _async_submit(
            hass,
            result,
            {} if step in {"older_login", "stream"} else _account(fake_device),
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == _name(fake_device)
    assert result["data"] == (
        entry_data(fake_device, encryption)
        if fake_device.dialect is TapoKasaDialect.SMART
        else _camera_data(fake_device)
    )
    assert result["result"].unique_id == _mac(fake_device)
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("hostname", "macaddress", "matched"),
    [
        pytest.param("c225_00c225", LOCAL_MAC, True, id="camera"),
        pytest.param("C210_A1B2C3", LOCAL_MAC, True, id="camera_upper_case"),
        pytest.param("d230_a1b2c3", LOCAL_MAC, True, id="doorbell"),
        pytest.param("tc65_a1b2c3", LOCAL_MAC, True, id="tc_camera"),
        pytest.param("td21_a1b2c3", LOCAL_MAC, True, id="td_doorbell"),
        pytest.param("TD20_A1B2C3", LOCAL_MAC, True, id="td_doorbell_upper_case"),
        pytest.param("h100", TAPO_HUB_MAC, True, id="sensor_hub"),
        pytest.param("h100_a1b2c3", TAPO_HUB_MAC, True, id="sensor_hub_with_mac_end"),
        pytest.param("H110", TAPO_HUB_MAC.upper(), True, id="infrared_sensor_hub"),
        pytest.param("kh100", KASA_HUB_MAC, True, id="kasa_sensor_hub"),
        pytest.param(
            "KH100_A1B2C3", KASA_HUB_MAC, True, id="kasa_sensor_hub_with_mac_end"
        ),
        pytest.param(
            "h100", TAPO_HUB_RANGE_MACS[0], True, id="sensor_hub_in_second_range"
        ),
        pytest.param(
            "H110_A1B2C3",
            TAPO_HUB_RANGE_MACS[1].upper(),
            True,
            id="infrared_sensor_hub_in_third_range",
        ),
        pytest.param(
            "kh100", KASA_HUB_RANGE_MACS[0], True, id="kasa_sensor_hub_in_second_range"
        ),
        pytest.param(
            "kh100_a1b2c3",
            KASA_HUB_RANGE_MACS[1],
            True,
            id="kasa_sensor_hub_in_third_range",
        ),
        pytest.param("h200_a1b2c3", LOCAL_MAC, True, id="camera_hub"),
        pytest.param("h500_a1b2c3", LOCAL_MAC, True, id="storage_camera_hub"),
        pytest.param("h100", LOCAL_MAC, False, id="sensor_hub_host_of_other_maker"),
        pytest.param("h122-373", LOCAL_MAC, False, id="other_maker"),
        pytest.param("h1200", LOCAL_MAC, False, id="other_maker_number"),
        pytest.param("kh100", TAPO_HUB_MAC, False, id="kasa_hub_in_tapo_range"),
        pytest.param("h100", KASA_HUB_MAC, False, id="tapo_hub_in_kasa_range"),
        pytest.param("p110", TAPO_HUB_MAC, False, id="tapo_plug_in_hub_range"),
        *(
            pytest.param(hostname, mac, False, id=f"{hostname}_in_range_{mac[:6]}")
            for hostname, mac in (
                ("p110", TAPO_HUB_RANGE_MACS[0]),
                ("p100", TAPO_HUB_RANGE_MACS[1]),
                ("kp115", KASA_HUB_RANGE_MACS[0]),
                ("ks240", KASA_HUB_RANGE_MACS[1]),
                ("kh100", TAPO_HUB_RANGE_MACS[1]),
                ("h100", KASA_HUB_RANGE_MACS[0]),
            )
        ),
        pytest.param("hs100", LOCAL_MAC, False, id="kasa_plug"),
        pytest.param("kp115", KASA_HUB_MAC, False, id="kasa_smart_plug"),
        pytest.param("h2", LOCAL_MAC, False, id="model_too_short"),
        pytest.param("h20", LOCAL_MAC, False, id="hub_model_too_short"),
        pytest.param("td2", LOCAL_MAC, False, id="doorbell_model_too_short"),
        pytest.param("td21", LOCAL_MAC, False, id="doorbell_without_mac_end"),
        pytest.param("tapo_hub", TAPO_HUB_MAC, False, id="name_without_model"),
        pytest.param("homeassistant", LOCAL_MAC, False, id="unrelated"),
    ],
)
async def test_dhcp_host_names(
    hass: HomeAssistant, hostname: str, macaddress: str, matched: bool
) -> None:
    """Test which announcements make Home Assistant offer a device to the integration.

    The matchers are read as Home Assistant loads them from the manifest, and
    matched the way its DHCP watcher does: the first six digits of the upper
    case MAC address against the prefix of a matcher that names one, and
    shell patterns on the lower case host name. A device that has an entry
    is followed whatever its host name, by the MAC address registered for
    it. A prefix only ever narrows a host name, since one alone would start
    an identification for every TP-Link router, switch and access point.
    """
    matchers = [
        {key: value for key, value in matcher.items() if key != "domain"}
        for matcher in await async_get_dhcp(hass)
        if matcher["domain"] == DOMAIN
    ]
    assert {"registered_devices": True} in matchers
    assert all(
        matcher.keys()
        in ({"registered_devices"}, {"hostname"}, {"hostname", "macaddress"})
        for matcher in matchers
    )
    assert (
        any(
            fnmatchcase(hostname.lower(), matcher["hostname"])
            and macaddress.upper()[:6]
            == matcher.get("macaddress", macaddress.upper())[:6]
            for matcher in matchers
            if "hostname" in matcher
        )
        is matched
    )


@pytest.mark.parametrize(
    ("fixture_name", "hostname"),
    [
        pytest.param("camera_c225", "c225_00c225", id="camera"),
        pytest.param("hub_h100", "h100", id="sensor_hub"),
        pytest.param("hub_kh100_tpap", "nursery-hub", id="renamed_sensor_hub"),
        pytest.param("hub_h200", "h200_00a200", id="camera_hub"),
    ],
)
async def test_dhcp_known_device(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    hostname: str,
) -> None:
    """Test that a known device announced at a new address moves its entry there.

    The device is recognised by its MAC address alone, whatever host name it
    announces, which is how a device configured under a host name no matcher
    knows is followed. Nothing is sent to the device, and the entry is
    reloaded.
    """
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    await hass.config_entries.async_setup(ENTRY_ID)
    assert entry.state is ConfigEntryState.LOADED

    result = await _async_start(
        hass,
        SOURCE_DHCP,
        _announcement(fake_device, hostname),
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST
    assert aioclient_mock.call_count == 0
    assert discovery.probes == []
    assert len(mock_setup_entry.mock_calls) == 2


@pytest.mark.parametrize(("answers", "reason", "placeholders"), IDENTIFICATION_FAILURES)
@pytest.mark.parametrize(
    ("source", "data"),
    [
        pytest.param(
            SOURCE_DHCP,
            DhcpServiceInfo(
                ip=OTHER_HOST, hostname="c225_000011", macaddress="020000000011"
            ),
            id="dhcp",
        ),
        pytest.param(
            SOURCE_INTEGRATION_DISCOVERY,
            {CONF_HOST: OTHER_HOST, CONF_MAC: "02:00:00:00:00:11", CONF_NAME: "C225"},
            id="search_of_a_hub",
        ),
    ],
)
async def test_discovery_identification_failure(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    answers: dict[str, dict[str, Any]],
    reason: str,
    placeholders: dict[str, str],
    source: str,
    data: Any,
) -> None:
    """Test that a discovered device is dropped when it cannot be used."""
    _unreachable(aioclient_mock, answers)

    result = await _async_start(hass, source, data)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert result["description_placeholders"] == placeholders


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param(SOURCE_DHCP, SOURCE_DHCP, id="dhcp_twice"),
        pytest.param(SOURCE_DHCP, SOURCE_INTEGRATION_DISCOVERY, id="dhcp_first"),
        pytest.param(SOURCE_INTEGRATION_DISCOVERY, SOURCE_DHCP, id="search_first"),
    ],
)
async def test_discovery_already_in_progress(
    hass: HomeAssistant,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    first: str,
    second: str,
) -> None:
    """Test that a device announced twice is offered once.

    DHCP discovery and the search of a hub entry bind the same MAC address,
    whichever finds the device first.
    """
    found = {
        SOURCE_DHCP: _announcement(fake_device),
        SOURCE_INTEGRATION_DISCOVERY: _found(fake_device, name="C225"),
    }
    assert (await _async_start(hass, first, found[first]))[
        "step_id"
    ] == "discovery_confirm"

    result = await _async_start(hass, second, found[second])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("platforms", [[]])
@pytest.mark.parametrize("loaded", [True, False], ids=["hub_set_up", "hub_not_set_up"])
@pytest.mark.parametrize("hub_mac", [False, True], ids=["own_mac", "hub_mac"])
async def test_dhcp_device_a_hub_lists(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    loaded: bool,
    hub_mac: bool,
) -> None:
    """Test a device announced on the network that a hub of the integration lists.

    While the entry of the hub is set up, a confirmation names the hub, and
    the device as the hub shows it in Home Assistant: it is reached through
    the hub as well, and stays one device once added on its own. A hub that
    lists the device with the MAC address of the device is named before the
    login, and only then. A
    hub that lists it with the MAC address of the hub, as some camera hub
    firmware does, is named once the login revealed the identifier of the
    device, before the device is added. A hub whose entry is not set up
    lists nothing, and the device is offered as any other. Either way, the
    device is then set up as any other, under its own MAC address.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    if hub_mac:
        _known_by_the_hub_mac(fake_device)
    PassthroughWire(aioclient_mock, camera, host=PAIRED_HOST)
    if loaded:
        with patch(f"custom_components.{DOMAIN}.async_setup_entry", async_setup_entry):
            await hass.config_entries.async_add(mock_config_entry)
        assert mock_config_entry.state is ConfigEntryState.LOADED
    else:
        mock_config_entry.add_to_hass(hass)

    result = await _async_start(
        hass,
        SOURCE_DHCP,
        DhcpServiceInfo(
            ip=PAIRED_HOST,
            hostname="c420_00c420",
            macaddress=identity(camera)["mac"].replace("-", "").lower(),
        ),
    )
    assert result["type"] is FlowResultType.FORM
    placeholders = {"name": "C420", "host": PAIRED_HOST}
    named = placeholders | {"name": _name(camera), "hub": mock_config_entry.title}
    if loaded and not hub_mac:
        assert result["step_id"] == "discovery_confirm_hub"
        assert result["description_placeholders"] == named
    else:
        assert result["step_id"] == "discovery_confirm"
        assert result["description_placeholders"] == placeholders

    result = await _async_submit(hass, result, {})
    assert result["step_id"] == "cloud_password"
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    if loaded and hub_mac:
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "hub_confirm"
        assert result["description_placeholders"] == named
        assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]
        result = await _async_submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(identity(camera)["mac"])
    assert result["data"][CONF_HOST] == PAIRED_HOST
    assert mock_setup_entry.await_args.args[1] is result["result"]


@pytest.mark.parametrize(
    ("announced", "name"),
    [
        pytest.param(True, {CONF_NAME: "C225"}, id="named_by_the_search"),
        pytest.param(False, {CONF_NAME: "C225"}, id="identified_over_http"),
        pytest.param(True, {}, id="named_after_the_identified_model"),
    ],
)
async def test_integration_discovery_of_another_device(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: bool,
    name: dict[str, str],
) -> None:
    """Test that a device no hub lists that the search of a hub found is set up.

    It is asked about with the steps of DHCP discovery, under the model the
    search names it after, which stands even when the identification goes
    over HTTP and reveals no model; without that name, it is named after the
    model the identification revealed.
    """
    if announced:
        discovery.result = _announced(fake_device, CAMERA)
    result = await _async_start(
        hass, SOURCE_INTEGRATION_DISCOVERY, _found(fake_device, **name)
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"name": "C225", "host": HOST}
    assert _placeholders(result) == result["description_placeholders"].keys()
    assert _digests(camera_wire) == 0

    result = await _async_submit(hass, result, {})
    assert result["step_id"] == "cloud_password"
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    result = await _async_submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == _camera_data(fake_device)
    assert result["result"].unique_id == _mac(fake_device)
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize("source", [SOURCE_DHCP, SOURCE_INTEGRATION_DISCOVERY])
async def test_device_identified_under_another_address(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    source: str,
) -> None:
    """Test a device that identifies under another MAC address than the one it was found by.

    A device with two network interfaces may take its address from DHCP with
    the one it does not report: it is set up under the one it reports. A host
    that answered the search of a hub under one address and reports another
    is no such device, and is dropped before anything is asked.
    """
    discovery.result = _announced(fake_device, CAMERA)
    result = await _async_start(hass, source, _discovered(source, OTHER_MAC))

    if source == SOURCE_INTEGRATION_DISCOVERY:
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "unsupported_device"
        return
    result = await _async_submit(hass, result, {})
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    result = await _async_submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == _mac(fake_device)


@pytest.mark.parametrize(
    "source", [SOURCE_USER, SOURCE_DHCP, SOURCE_INTEGRATION_DISCOVERY]
)
@pytest.mark.parametrize("announced", [False, True], ids=["over_http", "over_udp"])
async def test_device_that_reports_another_address_at_login(
    hass: HomeAssistant,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    source: str,
    announced: bool,
) -> None:
    """Test a device that logs in under another MAC address than the one told before.

    The address of a lease, of an answer to the search of a hub or of the
    identification may be the one of another device, whose entry would then
    drive this one. A device discovered by DHCP or typed by a user is set up
    under the address it reports at login, and a host the search of a hub
    found is dropped, whether or not its identification revealed an address.
    """
    if announced:
        discovery.result = _announced(fake_device, CAMERA) | {
            "mac": OTHER_ANNOUNCED_MAC
        }
    result = await _async_reach_login(hass, source, OTHER_MAC)
    assert result["step_id"] == "cloud_password"

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})

    if source == SOURCE_INTEGRATION_DISCOVERY:
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "unsupported_device"
        assert hass.config_entries.async_entries(DOMAIN) == []
        return
    result = await _async_submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == _mac(fake_device)


@pytest.mark.parametrize(
    ("source", "announced_mac"),
    [
        pytest.param(SOURCE_USER, OTHER_ANNOUNCED_MAC, id="user"),
        pytest.param(SOURCE_DHCP, None, id="dhcp"),
        pytest.param(SOURCE_DHCP, "00-00-00-00-00-00", id="dhcp_zero_announced"),
        pytest.param(SOURCE_INTEGRATION_DISCOVERY, None, id="search"),
        pytest.param(
            SOURCE_INTEGRATION_DISCOVERY,
            "00-00-00-00-00-00",
            id="search_zero_announced",
        ),
    ],
)
@UNUSABLE_MACS
async def test_device_that_reports_no_address_at_login(
    hass: HomeAssistant,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    source: str,
    announced_mac: str | None,
    reported: str,
) -> None:
    """Test that a device that does not know its MAC address is set up under the one told before.

    The address of the lease, of the answer to the search or of the
    identification stands, and one the identification tells that any device
    may report counts as none as well. An ignored offer of another device,
    whose entry has no data, does not get in the way.
    """
    MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id="00:00:5e:00:53:01"
    ).add_to_hass(hass)
    if announced_mac is not None:
        discovery.result = _announced(fake_device, CAMERA) | {"mac": announced_mac}
    identity(fake_device)["mac"] = reported
    result = await _async_reach_login(hass, source, OTHER_MAC)

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    result = await _async_submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == OTHER_MAC


@pytest.mark.parametrize("source", [SOURCE_DHCP, SOURCE_INTEGRATION_DISCOVERY])
async def test_discovery_at_the_address_of_an_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
    source: str,
) -> None:
    """Test that the device of an entry is not offered under the MAC address of another one.

    Its identification reveals no MAC address: the entry at its host and port
    stands for it, and nothing is logged in to.
    """
    entry = _update(hass, mock_config_entry)

    result = await _async_start(hass, source, _discovered(source, OTHER_MAC))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert _digests(camera_wire) == 0


async def test_dhcp_device_known_once_logged_in(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test a device announced under another MAC address than the one of its entry.

    The entry is only recognised by the address the device reports at login:
    it follows the device to its host, and no other entry is added.
    """
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    result = await _async_submit(
        hass,
        await _async_start(hass, SOURCE_DHCP, _discovered(SOURCE_DHCP, OTHER_MAC)),
        {},
    )

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.data[CONF_HOST] == HOST


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("platforms", [[]])
@pytest.mark.parametrize("hub_mac", [False, True], ids=["own_mac", "hub_mac"])
async def test_integration_discovery_of_a_device_a_hub_lists(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    hub_mac: bool,
) -> None:
    """Test a device the search of a hub found, which a hub of the integration lists.

    It is asked about under the name it has in Home Assistant, or under the
    one the search gives while nothing tells which device of Home Assistant
    it is. A hub that lists it with its own MAC address is named before the
    login; a hub that lists it with the MAC address of the hub is named once
    the login revealed the identifier of the device, before the device is
    added. Either way, the form of the password tells to turn on the setting
    that lets the device be reached directly, and the device is set up under
    its own MAC address.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    if hub_mac:
        _known_by_the_hub_mac(fake_device)
    PassthroughWire(aioclient_mock, camera, host=PAIRED_HOST)
    with patch(f"custom_components.{DOMAIN}.async_setup_entry", async_setup_entry):
        await hass.config_entries.async_add(mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    result = await _async_start(
        hass,
        SOURCE_INTEGRATION_DISCOVERY,
        {
            CONF_HOST: PAIRED_HOST,
            CONF_MAC: format_mac(identity(camera)["mac"]),
            CONF_NAME: "Hall camera",
        },
    )
    assert result["type"] is FlowResultType.FORM
    placeholders = {"name": "Hall camera", "host": PAIRED_HOST}
    named = placeholders | {"name": _name(camera), "hub": mock_config_entry.title}
    if hub_mac:
        assert result["step_id"] == "discovery_confirm"
        assert result["description_placeholders"] == placeholders
    else:
        assert result["step_id"] == "discovery_confirm_hub"
        assert result["description_placeholders"] == named
    assert _placeholders(result) == result["description_placeholders"].keys()

    result = await _async_submit(hass, result, {})
    assert result["step_id"] == "cloud_password"
    assert (
        "Third-Party Compatibility"
        in STRINGS["config"]["step"][result["step_id"]]["description"]
    )
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    if hub_mac:
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "hub_confirm"
        assert result["description_placeholders"] == named
        assert _placeholders(result) == named.keys()
        assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]
        result = await _async_submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(identity(camera)["mac"])
    assert result["data"][CONF_HOST] == PAIRED_HOST
    assert mock_setup_entry.await_args.args[1] is result["result"]


@pytest.mark.parametrize(
    ("host", "failure", "state"),
    [
        pytest.param(FORMER_HOST, None, ConfigEntryState.LOADED, id="set_up"),
        pytest.param(
            FORMER_HOST, ConfigEntryError, ConfigEntryState.SETUP_ERROR, id="refused"
        ),
        pytest.param(
            "camera.example",
            ConfigEntryNotReady,
            ConfigEntryState.SETUP_RETRY,
            id="host_name",
        ),
    ],
)
async def test_integration_discovery_leaves_an_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    host: str,
    failure: type[ConfigEntryError | ConfigEntryNotReady] | None,
    state: ConfigEntryState,
) -> None:
    """Test that the search only moves an entry whose device is not found where it is stored.

    An answer to the search may come from any host: an entry that is set up,
    or whose device was reached, keeps its address, and one stored under a
    host name keeps that name, which follows its device. The entry is not
    reloaded, and nothing is sent to the host.
    """
    entry = _update(hass, mock_config_entry, host=host)
    mock_setup_entry.side_effect = failure
    await hass.config_entries.async_setup(ENTRY_ID)
    assert entry.state is state

    result = await _async_start(hass, SOURCE_INTEGRATION_DISCOVERY, _found(fake_device))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == host
    assert entry.state is state
    assert mock_setup_entry.await_count == 1
    assert aioclient_mock.call_count == 0


async def test_integration_discovery_moves_an_entry_in_setup_retry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test that the search moves an entry in setup retry to the address its device answered from.

    Nothing is sent to the device: the flow aborts at once, and the entry
    is reloaded at its new address.
    """
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    mock_setup_entry.side_effect = ConfigEntryNotReady
    await hass.config_entries.async_setup(ENTRY_ID)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    mock_setup_entry.side_effect = None

    result = await _async_start(hass, SOURCE_INTEGRATION_DISCOVERY, _found(fake_device))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST
    assert entry.state is ConfigEntryState.LOADED
    assert aioclient_mock.call_count == 0
    assert discovery.probes == []
    assert len(mock_setup_entry.mock_calls) == 2


@pytest.mark.parametrize(
    ("fixture_name", "user_input"),
    [
        pytest.param("camera_c225", {}, id="camera"),
        pytest.param("chime_d100c", {CONF_USERNAME: ACCOUNT}, id="klap"),
        pytest.param("hub_h100", {CONF_USERNAME: ACCOUNT}, id="key_exchange_hub"),
        pytest.param("hub_kh100_klap", {CONF_USERNAME: ACCOUNT}, id="klap_hub"),
        pytest.param("hub_h100_tpap", {CONF_USERNAME: ACCOUNT}, id="spake2p_hub"),
        pytest.param("hub_h200", {}, id="camera_hub"),
    ],
)
async def test_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    encryption: TapoKasaEncryption,
    user_input: dict[str, str],
) -> None:
    """Test that the account is asked again, checked, then stored.

    A device of the SMART dialect, a sensor hub on any of its login schemes
    included, is offered its stored e-mail address back. The title of the
    flow and its form both name the entry and the address of its device.
    """
    entry = _update(hass, mock_config_entry, password="expired-password")
    result = _translated(await entry.start_reauth_flow(hass))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert (
        flow["context"]["title_placeholders"]
        == result["description_placeholders"]
        == {"host": HOST, "name": entry.title}
    )
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_USERNAME) == user_input.get(
        CONF_USERNAME
    )
    assert get_schema_suggested_value(schema, CONF_PASSWORD) is None

    result = await _async_submit(
        hass, result, user_input | {CONF_PASSWORD: "wrong-password"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    result = await _async_submit(hass, result, user_input | {CONF_PASSWORD: PASSWORD})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == entry_data(fake_device, encryption)


@pytest.mark.parametrize("step", WireStep)
async def test_reauth_login_crossed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    camera_wire: PassthroughWire,
    step: WireStep,
) -> None:
    """Test a reauthentication another client logs in during, then the same password."""
    entry = _update(hass, mock_config_entry, password="expired-password")
    result = _translated(await entry.start_reauth_flow(hass))
    camera_wire.cross(step)

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "login_crossed"}

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == _camera_data(fake_device)


async def test_logins_store_the_identity_of_the_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test that every login of a flow stores the kind and the identifier the device reports.

    The entry keeps others to start with. A reconfiguration of the camera
    account alone, which logs in to nothing, keeps them, whereas a
    reauthentication and a move to a new address log in and store those of
    the device in their place.
    """
    entry = _update(hass, mock_config_entry, **OTHER_IDENTITY, **STREAM_ACCOUNT)
    result = _translated(await entry.start_reconfigure_flow(hass))
    result = await _async_submit(hass, result, {"next_step_id": "reconfigure_stream"})
    result = await _async_submit(hass, result, NEW_STREAM_ACCOUNT)
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == entry_data(
        fake_device,
        TapoKasaEncryption.PASSTHROUGH,
        **OTHER_IDENTITY,
        **NEW_STREAM_ACCOUNT,
    )

    result = _translated(await entry.start_reauth_flow(hass))
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["reason"] == "reauth_successful"
    assert entry.data == entry_data(
        fake_device, TapoKasaEncryption.PASSTHROUGH, **NEW_STREAM_ACCOUNT
    )

    hass.config_entries.async_update_entry(entry, data=entry.data | OTHER_IDENTITY)
    result = _translated(await entry.start_reconfigure_flow(hass))
    result = await _async_submit(hass, result, {"next_step_id": "reconfigure_host"})
    result = await _async_identify(hass, result, {CONF_HOST: HOST})
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == _camera_data(fake_device, **NEW_STREAM_ACCOUNT)


@pytest.mark.parametrize("unique_id", [OTHER_MAC, "00:00:00:00:00:00"])
@pytest.mark.parametrize(
    "reported",
    ["", "00-00-00-00-00-00", "FF-FF-FF-FF-FF-FF", "00-00-5E-00-53-01"],
    ids=["none", "zeros", "ones", "other"],
)
@pytest.mark.parametrize("step", ["reauth", "reconfigure_host"])
async def test_device_of_an_entry_told_by_its_identifier(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    step: str,
    reported: str,
    unique_id: str,
) -> None:
    """Test that a device that reports another MAC address than its entry has is still its own.

    The entry is set up as long as its device reports the identifier it
    stored, so its account can be renewed and its address changed as well,
    whatever address the device reports. The entry keeps its unique id.
    """
    identity(fake_device)["mac"] = reported
    entry = _update(hass, mock_config_entry, host=FORMER_HOST, password="expired")
    hass.config_entries.async_update_entry(entry, unique_id=unique_id)
    if step == "reauth":
        hass.config_entries.async_update_entry(entry, data=entry.data | {"host": HOST})
        result = _translated(await entry.start_reauth_flow(hass))
        result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
        assert result["reason"] == "reauth_successful"
    else:
        hass.config_entries.async_update_entry(
            entry, data=entry.data | {CONF_PASSWORD: PASSWORD}
        )
        result = _translated(await entry.start_reconfigure_flow(hass))
        result = await _async_identify(hass, result, {CONF_HOST: HOST})
        assert result["reason"] == "reconfigure_successful"

    assert (entry.data[CONF_HOST], entry.data[CONF_PASSWORD]) == (HOST, PASSWORD)
    assert entry.unique_id == unique_id


async def test_reauth_with_another_device(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that an account accepted by another device than the one of the entry is not stored."""
    entry = _update(
        hass, mock_config_entry, **OTHER_IDENTITY, password="expired-password"
    )
    hass.config_entries.async_update_entry(entry, unique_id=OTHER_MAC)
    result = _translated(await entry.start_reauth_flow(hass))

    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data[CONF_PASSWORD] == "expired-password"


async def test_reauth_of_a_device_that_moves(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test an account asked again while the device takes another address.

    Home Assistant does not reload an entry whose setup failed when DHCP
    discovery moves it, so its form stays open: the account is checked at the
    new address, which the entry keeps.
    """
    entry = _update(
        hass, mock_config_entry, host=FORMER_HOST, password="expired-password"
    )
    entry.mock_state(hass, ConfigEntryState.SETUP_ERROR)
    form = _translated(await entry.start_reauth_flow(hass))
    assert form["description_placeholders"]["host"] == FORMER_HOST
    result = await _async_start(hass, SOURCE_DHCP, _announcement(fake_device))
    assert result["reason"] == "already_configured"
    assert entry.state is ConfigEntryState.SETUP_ERROR

    result = await _async_submit(hass, form, {CONF_PASSWORD: "wrong-password"})
    assert result["errors"] == {"base": "invalid_auth"}
    assert result["description_placeholders"]["host"] == HOST

    result = await _async_submit(hass, form, {CONF_PASSWORD: PASSWORD})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == entry_data(fake_device, TapoKasaEncryption.PASSTHROUGH)


@pytest.mark.parametrize(
    ("fixture_name", "account", "announce", "expected"),
    [
        pytest.param(
            "camera_c225",
            STREAM_ACCOUNT,
            False,
            partial(_camera_data, **STREAM_ACCOUNT),
            id="camera_identified_over_http",
        ),
        pytest.param(
            "chime_d100c",
            {},
            True,
            partial(entry_data, encryption=TapoKasaEncryption.KLAP),
            id="chime_identified_over_udp",
        ),
    ],
)
async def test_reconfigure_host(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    account: dict[str, str],
    announce: bool,
    expected: Callable[[FakeDevice], dict[str, Any]],
) -> None:
    """Test that an entry moves to the new address of its device.

    A device with a camera account is offered the choice of what to change;
    another one goes straight to its address, with the stored host offered.
    The stored port is not, as the identification selected it by itself.
    """
    if announce:
        discovery.result = _announced(fake_device, CHIME)
    entry = _update(hass, mock_config_entry, host=FORMER_HOST, **account)
    result = _translated(await entry.start_reconfigure_flow(hass))
    if account:
        assert result["type"] is FlowResultType.MENU
        assert result["step_id"] == "reconfigure"
        result = await _async_submit(hass, result, {"next_step_id": "reconfigure_host"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_host"
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_HOST) == FORMER_HOST
    assert get_schema_suggested_value(schema, CONF_PORT) is None

    result = await _async_identify(hass, result, {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == expected(fake_device)


@pytest.mark.parametrize(
    "fixture_name",
    ["hub_h100", "hub_h100_klap", "hub_kh100_tpap", "hub_h110", "hub_h500"],
)
async def test_reconfigure_hub_host(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    wire: Wire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test that a hub entry moves to the new address of its hub.

    A hub takes no camera account, so its address is all there is to change.
    It is identified again at the new address, over UDP when it answers
    there and over HTTP otherwise, and logged in to with the stored account.
    Its login scheme and its channel stay as they are, and its login
    generation is never lowered.
    """
    _announce(discovery, fake_device)
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    data = dict(entry.data)
    result = _translated(await entry.start_reconfigure_flow(hass))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_host"

    result = await _async_identify(hass, result, {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    stored = entry.data[CONF_CONNECTION]
    assert entry.data == data | {
        CONF_HOST: HOST,
        CONF_CONNECTION: data[CONF_CONNECTION]
        | {"login_version": stored["login_version"]},
    }
    assert stored["login_version"] >= (data[CONF_CONNECTION]["login_version"] or 0)


@pytest.mark.parametrize("fixture_name", ["hub_h100_klap"])
async def test_reauth_of_hub_turning_the_client_away(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, wire: Wire
) -> None:
    """Test a hub whose third-party compatibility turns the client away at reauthentication.

    The form names the setting instead of calling the account wrong, and the
    account is stored once the hub lets the client in again.
    """
    assert isinstance(wire, KlapWire)
    entry = _update(hass, mock_config_entry, password="expired-password")
    result = _translated(await entry.start_reauth_flow(hass))
    wire.refusal = HTTPStatus.FORBIDDEN

    result = await _async_submit(
        hass, result, {CONF_USERNAME: ACCOUNT, CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "third_party_compatibility"}
    assert entry.data[CONF_PASSWORD] == "expired-password"

    wire.refusal = None
    result = await _async_submit(
        hass, result, {CONF_USERNAME: ACCOUNT, CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == PASSWORD


# What a device answers in place of a camera announces to steer its login to
# the MD5 form of the password: older login generations, or none at all.
WEAK_CAMERA_ANNOUNCEMENTS: Final = [
    pytest.param({"encrypt_type": ["1", "2"]}, id="older_generations"),
    pytest.param({"encrypt_type": None}, id="no_generation"),
]


def _weak_camera(
    discovery: DiscoveryWire, device: FakeDevice, announced: dict[str, Any]
) -> None:
    """Make a camera announce the login generations given, or none when None."""
    discovery.result = {
        key: value
        for key, value in (_announced(device, CAMERA) | announced).items()
        if value is not None
    }


@pytest.mark.parametrize(
    ("announced", "secure", "stored"),
    [
        pytest.param(["1", "2"], True, SECURE_GENERATION, id="updated"),
        pytest.param(None, True, SECURE_GENERATION, id="no_generation"),
        pytest.param(["1", "2"], False, 2, id="older_login"),
        pytest.param(None, False, None, id="older_login_without_generation"),
    ],
)
async def test_user_flow_stores_the_generation_proved(
    hass: HomeAssistant,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: list[str] | None,
    secure: bool,
    stored: int | None,
) -> None:
    """Test the login generation stored for a camera that announces older ones, or none.

    A camera that takes the secure login is known for it from then on,
    whatever it announced, so that its entry never sends the MD5 form of the
    password. The older login keeps the generation announced.
    """
    camera_wire.secure = secure
    _weak_camera(discovery, fake_device, {"encrypt_type": announced})
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    result = await _async_submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CONNECTION]["login_version"] == stored
    assert any("hashed" in login for login in camera_wire.logins) is not secure


@pytest.mark.parametrize("announced", WEAK_CAMERA_ANNOUNCEMENTS)
async def test_reconfigure_host_keeps_login_generation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: dict[str, Any],
) -> None:
    """Test a device at the new address that steers its login to the MD5 form.

    It announces older login generations and invites the MD5 form of the
    password, which can be replayed. The login generation known of the
    device of the entry is kept, so the stored password is never sent in
    that form, and the address form tells that the login was refused.
    """
    camera_wire.secure = False
    _weak_camera(discovery, fake_device, announced)
    entry = _update(
        hass,
        mock_config_entry,
        host=FORMER_HOST,
        connection=mock_config_entry.data[CONF_CONNECTION]
        | {"login_version": SECURE_GENERATION},
    )
    result = _translated(await entry.start_reconfigure_flow(hass))

    result = await _async_identify(hass, result, {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_host"
    assert result["errors"] == {"base": "invalid_auth"}
    assert camera_wire.logins
    assert not any("hashed" in login for login in camera_wire.logins)
    assert entry.data[CONF_HOST] == FORMER_HOST


@pytest.mark.parametrize("announced", WEAK_CAMERA_ANNOUNCEMENTS)
async def test_reconfigure_host_keeps_spake2p_camera_login(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: dict[str, Any],
) -> None:
    """Test a camera on SPAKE2+ whose new address announces the older login.

    That login sends a form of the password, so it is never tried after
    SPAKE2+: the address form tells that the device is not supported, and
    the entry keeps its address and its login.
    """
    _weak_camera(discovery, fake_device, announced)
    entry = _update(
        hass,
        mock_config_entry,
        host=FORMER_HOST,
        connection=mock_config_entry.data[CONF_CONNECTION]
        | {"encryption": TapoKasaEncryption.TPAP},
    )
    data = dict(entry.data)
    result = _translated(await entry.start_reconfigure_flow(hass))

    result = await _async_identify(hass, result, {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_host"
    assert result["errors"] == {"base": "unsupported_device"}
    assert not camera_wire.logins
    assert entry.data == data


@pytest.mark.parametrize("fixture_name", ["hub_h100_klap", "hub_h100_tpap"])
@pytest.mark.parametrize(
    "announced",
    [pytest.param(KEY_EXCHANGE_HUB, id="udp"), pytest.param(None, id="http")],
)
async def test_reconfigure_host_never_moves_to_key_exchange(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced: dict[str, Any] | None,
) -> None:
    """Test a sensor hub on KLAP or SPAKE2+ whose new address answers the key exchange.

    The key exchange of older firmware hands the password, or its SHA-1
    digest, to whatever answers, so it is never tried after a stronger
    login, whether the address announces it over UDP or answers it over
    HTTP: the address form tells that the device is not supported, and the
    entry keeps its address and its login.
    """
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    data = dict(entry.data)
    aioclient_mock.clear_requests()
    impostor = AesWire(
        aioclient_mock,
        fake_device,
        TapoKasaCredentials(username=ACCOUNT, password=PASSWORD),
        host=HOST,
        login_version=None,
    )
    discovery.result = None if announced is None else _announced(fake_device, announced)
    result = _translated(await entry.start_reconfigure_flow(hass))

    result = await _async_identify(hass, result, {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_host"
    assert result["errors"] == {"base": "unsupported_device"}
    assert not impostor.logins
    assert entry.data == data


async def test_reconfigure_host_offers_forwarded_port(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a port the identification would not select is offered back."""
    entry = _update(
        hass,
        mock_config_entry,
        connection=mock_config_entry.data[CONF_CONNECTION]
        | {CONF_PORT: FORWARDED_PORT},
    )

    result = _translated(await entry.start_reconfigure_flow(hass))

    assert result["step_id"] == "reconfigure_host"
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_PORT)
        == FORWARDED_PORT
    )


@pytest.mark.parametrize("step", WireStep)
async def test_reconfigure_host_login_crossed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
    step: WireStep,
) -> None:
    """Test a reconfiguration another client logs in during, then the same address again.

    The identification sends the first request of a login too, which tells a
    camera whether or not its challenge holds a proof.
    """
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    result = _translated(await entry.start_reconfigure_flow(hass))
    camera_wire.cross(step, 2)

    result = await _async_identify(hass, result, {CONF_HOST: HOST})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_host"
    assert result["errors"] == {"base": "login_crossed"}
    assert entry.data[CONF_HOST] == FORMER_HOST

    result = await _async_identify(hass, result, {CONF_HOST: HOST})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == HOST


async def test_reconfigure_host_failure(
    hass: HomeAssistant,
    login_clock: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test that a failed identification or login comes back to the address form.

    The form offers the address that was typed, not the one of the entry.
    """
    _unreachable(aioclient_mock, {KLAP_REQUEST: {"content": b""}})
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    result = _translated(await entry.start_reconfigure_flow(hass))

    result = await _async_identify(hass, result, {CONF_HOST: OTHER_HOST})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_host"
    assert result["errors"] == {"base": "unsupported_device"}
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST)
        == OTHER_HOST
    )

    camera_wire.blocked = SUSPENSION
    result = await _async_identify(hass, result, {CONF_HOST: HOST})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_host"
    assert result["errors"] == {"base": "account_locked"}
    assert result["description_placeholders"] == {"minutes": "29"}

    camera_wire.blocked = 0
    login_clock.return_value += SUSPENSION
    result = await _async_identify(hass, result, {CONF_HOST: HOST})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == HOST


async def test_reconfigure_host_of_an_entry_that_changes(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test that the address form starts from the entry as it is.

    The address offered is the one the entry has once the form is shown, and
    the accounts it has once the form is submitted are the ones that log in
    and that it keeps.
    """
    entry = _update(
        hass,
        mock_config_entry,
        host=FORMER_HOST,
        password="expired-password",
        **STREAM_ACCOUNT,
    )
    result = _translated(await entry.start_reconfigure_flow(hass))
    hass.config_entries.async_update_entry(
        entry, data=entry.data | {CONF_HOST: OTHER_HOST}
    )
    result = await _async_submit(hass, result, {"next_step_id": "reconfigure_host"})
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST)
        == OTHER_HOST
    )

    hass.config_entries.async_update_entry(
        entry, data=entry.data | {CONF_PASSWORD: PASSWORD} | NEW_STREAM_ACCOUNT
    )
    result = await _async_identify(hass, result, {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == _camera_data(fake_device, **NEW_STREAM_ACCOUNT)


@pytest.mark.parametrize("fixture_name", ["hub_h100"])
async def test_reconfigure_host_after_another_host(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test that a host typed by mistake does not count against the device of the entry.

    It speaks a stronger login scheme than the hub of the entry and refuses
    the account: the hub is still taken at its own address afterwards.
    """
    KlapWire(
        aioclient_mock,
        FakeDevice.load("chime_d100c"),
        TapoKasaCredentials(username=ACCOUNT, password="another-password"),
        base=f"http://{OTHER_HOST}",
    )
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    result = _translated(await entry.start_reconfigure_flow(hass))
    result = await _async_identify(hass, result, {CONF_HOST: OTHER_HOST})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST)
        == OTHER_HOST
    )

    _announce(discovery, fake_device)
    result = await _async_identify(hass, result, {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == HOST


@pytest.mark.parametrize(
    ("announced_mac", "unique_id", "digests"),
    [
        pytest.param(OTHER_ANNOUNCED_MAC, None, 0, id="mac_announced"),
        pytest.param(None, OTHER_MAC, 1, id="mac_read_at_login"),
        pytest.param(
            OTHER_ANNOUNCED_MAC, OTHER_MAC, 1, id="mac_of_the_entry_announced"
        ),
    ],
)
async def test_reconfigure_host_with_another_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    announced_mac: str | None,
    unique_id: str | None,
    digests: int,
) -> None:
    """Test that an entry does not move to another device.

    Neither does it when the device announces the MAC address of the entry
    and reports its own at login.
    """
    if announced_mac is not None:
        discovery.result = _announced(fake_device, CAMERA) | {"mac": announced_mac}
    entry = _update(hass, mock_config_entry, **OTHER_IDENTITY, host=FORMER_HOST)
    hass.config_entries.async_update_entry(
        entry, unique_id=unique_id or entry.unique_id
    )
    result = _translated(await entry.start_reconfigure_flow(hass))

    result = await _async_identify(hass, result, {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data[CONF_HOST] == FORMER_HOST
    assert _digests(camera_wire) == digests


@pytest.mark.parametrize("unique_id", [None, "00:00:00:00:00:00"], ids=["own", "zeros"])
async def test_reconfigure_host_of_device_announcing_another_address(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    unique_id: str | None,
) -> None:
    """Test that the stored password never goes to a device that announces another address.

    The device is the one of the entry, which only its login would tell: the
    reconfiguration stops at the MAC address it announces, whereas adding the
    device at its new address moves the entry there.
    """
    discovery.result = _announced(fake_device, CAMERA) | {"mac": OTHER_ANNOUNCED_MAC}
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    hass.config_entries.async_update_entry(
        entry, unique_id=unique_id or entry.unique_id
    )
    result = _translated(await entry.start_reconfigure_flow(hass))

    result = await _async_identify(hass, result, {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data[CONF_HOST] == FORMER_HOST
    assert _digests(camera_wire) == 0

    result = await _async_reach_login(hass, SOURCE_USER, OTHER_MAC)
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.data[CONF_HOST] == HOST


async def test_reconfigure_host_of_another_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test that an entry does not move to the address of another entry."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=OTHER_MAC,
        data=mock_config_entry.data,
    ).add_to_hass(hass)
    entry = _update(hass, mock_config_entry, host=FORMER_HOST)
    result = _translated(await entry.start_reconfigure_flow(hass))

    result = await _async_identify(hass, result, {CONF_HOST: HOST})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == FORMER_HOST
    assert _digests(camera_wire) == 0


@pytest.mark.parametrize(
    ("fixture_name", "result_type"),
    [
        pytest.param("camera_c225", FlowResultType.MENU, id="camera"),
        pytest.param(HUB_FIXTURE, FlowResultType.FORM, id="hub"),
        pytest.param("hub_h100", FlowResultType.FORM, id="sensor_hub"),
    ],
)
async def test_reconfigure_loaded_entry_without_camera_account(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    encryption: TapoKasaEncryption,
    result_type: FlowResultType,
) -> None:
    """Test that a loaded device tells whether a camera account can be added."""
    device = await async_connect(
        async_get_clientsession(hass, verify_ssl=False),
        connection_of(encryption, fake_device.dialect),
        TapoKasaCredentials(
            username=mock_config_entry.data[CONF_USERNAME], password=PASSWORD
        ),
    )
    mock_config_entry.add_to_hass(hass)
    mock_config_entry.runtime_data = TapoKasaRuntimeData(device=device, coordinators={})
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)

    result = _translated(await mock_config_entry.start_reconfigure_flow(hass))

    assert result["type"] is result_type
    mock_config_entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await device.async_close()


async def test_camera_account_checked_by_the_stream_integration(
    hass: HomeAssistant,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    stream_check: AsyncMock,
) -> None:
    """Test the check of a camera account by the stream integration itself.

    Only PyAV is replaced: the standard definition stream is opened with the
    options of the stream integration, and a refusal of the camera comes
    back as an error of the camera account. A camera that has locked its video
    turns every request down as a bad one.
    """
    assert await async_setup_component(hass, "stream", {})
    stream_check.side_effect = async_check_stream_client_error
    result = await _async_identify(hass, await _async_start(hass), {CONF_HOST: HOST})
    result = await _async_submit(hass, result, {CONF_PASSWORD: PASSWORD})

    with patch(
        AV_OPEN,
        side_effect=[
            av.HTTPUnauthorizedError(-1, "Server returned 401 Unauthorized"),
            av.HTTPBadRequestError(-1, "Server returned 400 Bad Request"),
            MagicMock(),
        ],
    ) as av_open:
        result = await _async_submit(hass, result, STREAM_ACCOUNT)
        assert result["errors"] == {"base": "invalid_stream_auth"}

        result = await _async_submit(hass, result, STREAM_ACCOUNT)
        assert result["errors"] == {"base": "stream_locked"}

        result = await _async_submit(hass, result, STREAM_ACCOUNT)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == _camera_data(fake_device, **STREAM_ACCOUNT)
    assert [call.args for call in av_open.call_args_list] == [(STREAM_URL,)] * 3
    assert av_open.call_args.kwargs["options"]["rtsp_flags"] == "prefer_tcp"


@pytest.mark.parametrize(
    ("account", "stored", "options"),
    [
        pytest.param(NEW_STREAM_ACCOUNT, NEW_STREAM_ACCOUNT, OPTIONS, id="replaced"),
        pytest.param({}, {}, {}, id="removed"),
    ],
)
async def test_reconfigure_stream(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    stream_check: AsyncMock,
    fake_device: FakeDevice,
    account: dict[str, str],
    stored: dict[str, str],
    options: dict[str, Any],
) -> None:
    """Test that the camera account is checked before it is replaced, or removed.

    Only the user name is offered back, never the password. The options,
    which only apply with a camera account, are kept while the entry has one.
    """
    entry = _update(hass, mock_config_entry, **STREAM_ACCOUNT)
    hass.config_entries.async_update_entry(entry, options=OPTIONS)
    result = _translated(await entry.start_reconfigure_flow(hass))
    result = await _async_submit(hass, result, {"next_step_id": "reconfigure_stream"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_stream"
    assert result["description_placeholders"] == {"host": HOST}
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_STREAM_USERNAME) == "viewer"
    assert get_schema_suggested_value(schema, CONF_STREAM_PASSWORD) is None

    result = await _async_submit(
        hass, result, {CONF_STREAM_PASSWORD: NEW_STREAM_ACCOUNT[CONF_STREAM_PASSWORD]}
    )
    assert result["errors"] == {CONF_STREAM_USERNAME: "incomplete_stream_account"}
    stream_check.assert_not_awaited()

    stream_check.side_effect = StreamOpenClientError("", StreamClientError.Unauthorized)
    result = await _async_submit(hass, result, NEW_STREAM_ACCOUNT)
    assert result["errors"] == {"base": "invalid_stream_auth"}
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_STREAM_USERNAME)
        == "watcher"
    )

    stream_check.side_effect = StreamOpenClientError("", StreamClientError.Other)
    result = await _async_submit(hass, result, NEW_STREAM_ACCOUNT)
    assert result["errors"] == {"base": "cannot_connect_stream"}

    stream_check.side_effect = None
    result = await _async_submit(hass, result, account)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == entry_data(
        fake_device, TapoKasaEncryption.PASSTHROUGH, **stored
    )
    assert entry.options == options


@pytest.mark.parametrize(
    "account", [NEW_STREAM_ACCOUNT, {}], ids=["replaced", "removed"]
)
async def test_reconfigure_stream_of_a_device_that_moves(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    stream_check: AsyncMock,
    fake_device: FakeDevice,
    account: dict[str, str],
) -> None:
    """Test a camera account changed while the device takes another address.

    The account is checked at the address DHCP discovery gave the entry
    after the form was shown, and the entry keeps that address.
    """
    entry = _update(hass, mock_config_entry, host=FORMER_HOST, **STREAM_ACCOUNT)
    form = _translated(await entry.start_reconfigure_flow(hass))
    form = await _async_submit(hass, form, {"next_step_id": "reconfigure_stream"})
    assert form["description_placeholders"] == {"host": FORMER_HOST}
    result = await _async_start(hass, SOURCE_DHCP, _announcement(fake_device))
    assert result["reason"] == "already_configured"

    result = await _async_submit(hass, form, account)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == entry_data(
        fake_device, TapoKasaEncryption.PASSTHROUGH, **account
    )
    assert [URL(call.args[1]).host for call in stream_check.await_args_list] == (
        [HOST] if account else []
    )


async def test_options(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_setup_entry: AsyncMock
) -> None:
    """Test that the options of an entry with the camera account are stored.

    The stored options are offered back, and the entry is reloaded with the
    new ones, without a stored one that the integration does not know.
    """
    entry = _update(hass, mock_config_entry, **STREAM_ACCOUNT)
    hass.config_entries.async_update_entry(
        entry, options={"rtsp_transport": "udp", CONF_TIME_SYNC: False}
    )
    assert entry.supports_options

    result = _translated(
        await hass.config_entries.options.async_init(entry.entry_id), "options"
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    schema = result["data_schema"].schema
    assert [str(key) for key in schema] == [CONF_TIME_SYNC]
    assert get_schema_suggested_value(schema, CONF_TIME_SYNC) is False

    result = _translated(
        await hass.config_entries.options.async_configure(result["flow_id"], OPTIONS),
        "options",
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == OPTIONS
    await hass.async_block_till_done()
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize("fixture_name", ["hub_h100", "hub_kh100_tpap", "hub_h110"])
async def test_hub_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    fake_device: FakeDevice,
) -> None:
    """Test that the entry of a sensor hub offers the synchronisation of its clock.

    The hub takes the time itself, without a camera account, and has no
    stream: the clock is its only option. The entry is reloaded with it.
    """
    entry = _update(hass, mock_config_entry)
    assert entry.supports_options

    result = _translated(
        await hass.config_entries.options.async_init(entry.entry_id), "options"
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert [str(key) for key in result["data_schema"].schema] == [CONF_TIME_SYNC]

    result = _translated(
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_TIME_SYNC: True}
        ),
        "options",
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_TIME_SYNC: True}
    await hass.async_block_till_done()
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize("fixture_name", ["hub_h100", "hub_kh100_klap"])
async def test_hub_options_kept(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    wire: Wire,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
) -> None:
    """Test that a sensor hub keeps its options when its entry is updated.

    It has no camera account, which its options do without.
    """
    _announce(discovery, fake_device)
    entry = _update(hass, mock_config_entry)
    hass.config_entries.async_update_entry(entry, options={CONF_TIME_SYNC: True})

    result = _translated(await entry.start_reconfigure_flow(hass))
    result = await _async_identify(hass, result, {CONF_HOST: HOST})
    assert result["reason"] == "reconfigure_successful"
    assert entry.options == {CONF_TIME_SYNC: True}

    result = _translated(await entry.start_reauth_flow(hass))
    result = await _async_submit(hass, result, _account(fake_device))
    assert result["reason"] == "reauth_successful"
    assert entry.options == {CONF_TIME_SYNC: True}


@pytest.mark.parametrize("fixture_name", ["chime_d100c", "hub_h200", "hub_h500"])
async def test_no_options(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test that the entry of a chime or of a camera hub has no options.

    A chime only reads the time, and a camera hub takes it through ONVIF
    only, without a stream to offer it.
    """
    entry = _update(hass, mock_config_entry)

    assert not entry.supports_options


@pytest.mark.parametrize("fixture_name", ["camera_c225", "doorbell_d225"])
async def test_options_without_camera_account(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test that a camera or doorbell without the camera account is told what is missing.

    Its entry offers options all the same, since a reconfiguration can add
    the account while Home Assistant keeps the answer for the life of the
    entry, and the options flow stops on the account it needs.
    """
    entry = _update(hass, mock_config_entry)
    assert entry.supports_options

    result = _translated(
        await hass.config_entries.options.async_init(entry.entry_id), "options"
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "camera_account_required"
    assert entry.options == {}


@pytest.mark.parametrize("fixture_name", ["chime_d100c", "hub_h200"])
async def test_options_rest_on_the_stored_kind(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a camera account gives no options to an entry of another kind.

    Whether an entry has options rests on the kind and the dialect its data
    store, which the device keeps for its life, never on the camera account,
    which a reconfiguration adds or removes.
    """
    entry = _update(hass, mock_config_entry, **STREAM_ACCOUNT)

    assert not entry.supports_options


async def test_options_follow_the_reconfigured_camera_account(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    fake_device: FakeDevice,
    encryption: TapoKasaEncryption,
) -> None:
    """Test the options of a camera whose camera account a reconfiguration changes.

    Home Assistant reads whether an entry has options once, and keeps the
    answer through the reconfigurations and reloads of the same entry. The
    entry of the camera offers them before its account is added, takes them
    once a reconfiguration added it, and loses them once another removed it,
    a form opened before the removal included.
    """
    device = await async_connect(
        async_get_clientsession(hass, verify_ssl=False),
        connection_of(encryption, fake_device.dialect),
        TapoKasaCredentials(
            username=mock_config_entry.data[CONF_USERNAME], password=PASSWORD
        ),
    )
    entry = _update(hass, mock_config_entry)
    assert entry.supports_options

    entry.runtime_data = TapoKasaRuntimeData(device=device, coordinators={})
    entry.mock_state(hass, ConfigEntryState.LOADED)
    result = _translated(await entry.start_reconfigure_flow(hass))
    assert result["type"] is FlowResultType.MENU
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await device.async_close()
    result = await _async_submit(hass, result, {"next_step_id": "reconfigure_stream"})
    result = await _async_submit(hass, result, STREAM_ACCOUNT)
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_STREAM_USERNAME] == STREAM_ACCOUNT[CONF_STREAM_USERNAME]
    assert entry.supports_options
    # The reloads scheduled before the first one set the integration up would
    # end with it as a single setup.
    await hass.async_block_till_done()

    result = _translated(
        await hass.config_entries.options.async_init(entry.entry_id), "options"
    )
    assert [str(key) for key in result["data_schema"].schema] == list(OPTIONS)
    result = _translated(
        await hass.config_entries.options.async_configure(result["flow_id"], OPTIONS),
        "options",
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == OPTIONS

    opened = _translated(
        await hass.config_entries.options.async_init(entry.entry_id), "options"
    )
    assert opened["type"] is FlowResultType.FORM
    result = _translated(await entry.start_reconfigure_flow(hass))
    result = await _async_submit(hass, result, {"next_step_id": "reconfigure_stream"})
    result = await _async_submit(hass, result, {})
    assert result["reason"] == "reconfigure_successful"
    assert CONF_STREAM_USERNAME not in entry.data
    assert entry.options == {}
    assert entry.supports_options

    result = _translated(
        await hass.config_entries.options.async_configure(opened["flow_id"], OPTIONS),
        "options",
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "camera_account_required"
    assert entry.options == {}
    await hass.async_block_till_done()
    assert len(mock_setup_entry.mock_calls) == 3


async def test_no_options_for_ignored_device(hass: HomeAssistant) -> None:
    """Test that an ignored device, of which nothing is known, has no options."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IGNORE,
        unique_id=OTHER_MAC,
        data={},
    )
    entry.add_to_hass(hass)

    assert not entry.supports_options
