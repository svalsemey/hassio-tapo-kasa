"""Tests of the coordinators of the Tapo / Kasa integration."""

import ast
from asyncio import Event as AsyncEvent, gather, sleep, timeout
from base64 import b64encode
from collections.abc import Callable, Generator, Iterator
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta
from functools import partial
import gc
from http import HTTPStatus
from inspect import get_annotations
from itertools import chain, count, repeat
from json import dumps, loads
import logging
from operator import attrgetter
from pathlib import Path
from string import Formatter
from typing import Any, Final
from unittest.mock import DEFAULT, Mock, patch
from weakref import ref
from zoneinfo import ZoneInfo

from aiohttp import ClientConnectionError
from custom_components.tapo_kasa import async_remove_config_entry_device
from custom_components.tapo_kasa.client import (
    MEDIA_PORT,
    JsonObject,
    TapoKasaAuthError,
    TapoKasaCardStatus,
    TapoKasaChildFailureError,
    TapoKasaChildOfflineError,
    TapoKasaCompatibilityError,
    TapoKasaConnectionError,
    TapoKasaCrossedLoginError,
    TapoKasaDevice,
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
    TapoKasaQuery,
    TapoKasaResponseError,
    TapoKasaRetryableError,
    TapoKasaSessionLostError,
    TapoKasaStreamBusyError,
    TapoKasaStreamLockedError,
    TapoKasaTimeoutError,
    TapoKasaUnsupportedError,
    catalog,
)
from custom_components.tapo_kasa.client.const import (
    CODE_MISSING_PARAMS,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT,
    LOCKOUT_DELAY,
)
from custom_components.tapo_kasa.client.crypto import sha256_hex
from custom_components.tapo_kasa.client.transport import suspend
from custom_components.tapo_kasa.const import (
    BATTERY_UPDATE_INTERVAL,
    CHILD_ADOPTION_WINDOW,
    CHILD_REMOVAL_LISTS,
    CONF_KIND,
    DOMAIN,
    HUB_UPDATE_INTERVAL,
    SIGNAL_INHERITED,
    SIGNAL_NEW_DEVICE,
    UPDATE_INTERVAL,
)
from custom_components.tapo_kasa.coordinator import (
    COMPANION_QUERIES,
    SHARED_QUERIES,
    TapoKasaConfigEntry,
    TapoKasaCoordinator,
    TapoKasaTriggerCallback,
    TapoKasaTriggerPoller,
    entry_key,
)
from custom_components.tapo_kasa.entity import async_execute
from custom_components.tapo_kasa.failures import (
    credentials_refused,
    error_translation,
    lockout_delay,
    retry_delay,
)
from custom_components.tapo_kasa.handover import async_inherit
from custom_components.tapo_kasa.hub_events import TapoKasaHubEvents
from custom_components.tapo_kasa.identity import link_identifier, mac_identifier
from custom_components.tapo_kasa.issues import async_follow_reachability, entry_scope
from custom_components.tapo_kasa.listing import (
    async_listing_hub,
    async_shows,
    product_names,
)
from custom_components.tapo_kasa.placement import (
    async_apply_placement,
    async_place_device,
)
from custom_components.tapo_kasa.products import (
    async_claiming_entries,
    async_product_entries,
    listed_under,
    shown_name,
)
from custom_components.tapo_kasa.record import TapoKasaProductRecord, TapoKasaRecord
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import (
    RELOAD_AFTER_UPDATE_DELAY,
    SOURCE_IGNORE,
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_DEVICE_ID,
    CONF_HOST,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    HomeAssistantError,
)
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.registry import SAVE_DELAY, SAVE_DELAY_LONG
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

from .conftest import (
    ATTEMPTS,
    DEFAULT_FIXTURE,
    ENTRY_ID,
    GARDEN_APART,
    GENERAL_HUB,
    GIVE_UP_REFUSALS,
    HOURLY_REFRESHES,
    HUB_CAMERA_ID,
    HUB_FIXTURE,
    HUB_SENSOR_ID,
    INTEGRATION_LOGGER,
    NO_SUCH_METHOD,
    PORCH_APART,
    REFUSED,
    REQUEST_REFUSALS,
    SHED_APART,
    SUSPENSION,
    UNKNOWN_CODE,
    UNLISTED_ID,
    Gate,
    advance,
    apart_refusals,
    async_add_own_entry,
    config_entry_of,
    encryption_of,
    entered_states,
    entry_data,
    flow_sources,
    give_unpair_button,
    give_up,
    identifier_of,
    identity,
    missed_refresh,
    setup_integration,
    state_of,
    until_held,
    until_reached,
    wire_of,
)
from .fake_device import (
    CHILD_LIST,
    COMPONENT_LIST,
    COMPONENT_LIST_KEY,
    FakeDevice,
    fixture_content,
    general_entries,
    general_without_list,
    listed_entries,
)
from .wire_klap import HANDSHAKE1, HANDSHAKE2, REQUEST, KlapWire
from .wire_media import JPEG, MediaWire
from .wire_passthrough import HOST, PassthroughWire, WireStep
from .wire_tpap import REGISTER, TpapWire

# Folder of the integration.
INTEGRATION: Final = Path(__file__).parents[1] / "custom_components" / DOMAIN

# Texts of the translated exceptions, by translation key.
MESSAGES: Final = loads(
    (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
)["exceptions"]

# Modules of the Home Assistant layer the scan of the uses of the reads leaves
# out, and the declarations of the coordinator it leaves out: the diagnostics
# show every read whatever its use, and the declarations name the reads they
# classify.
UNSCANNED_MODULES: Final = frozenset({"diagnostics.py"})
UNSCANNED_DECLARATIONS: Final = frozenset({"SHARED_QUERIES", "COMPANION_QUERIES"})

# Uses of a read, besides the read an entity description listens with, that
# only serve the entities listening to that read, or to the read it comes
# with: module, function, None at module level, and read. Each was checked
# by hand: the night light level, the hub siren status, the music, the quick
# responses, the reboot schedule, the lens linkage, the motion detection
# switch of a hub child, the alarm triggers and the firmware entities read
# their own read, and the firmware entities and the music player the reads
# that come with it.
ENTITY_READS: Final = frozenset(
    {
        ("entity.py", "reboot_request", catalog.REBOOT_SCHEDULE),
        ("light.py", None, catalog.NIGHT_LIGHT),
        ("media_player.py", "_has_music", catalog.MUSIC_CONFIG),
        ("media_player.py", "_tracks", catalog.MUSIC_LIST),
        ("select.py", "_quick_responses", catalog.QUICK_RESPONSES),
        ("select.py", "_reports_linkage", catalog.LENS_LINKAGE),
        ("siren.py", None, catalog.HUB_SIREN_STATUS),
        ("switch.py", "_alarm_events", catalog.ALERT_EVENT_TYPES),
        ("switch.py", "_child_motion_request", catalog.MOTION_DETECTION),
        ("update.py", None, catalog.FIRMWARE_LATEST),
        ("update.py", None, catalog.SMART_LATEST_FW),
        ("update.py", "_camera_auto_update", catalog.AUTO_UPGRADE),
        ("update.py", "_camera_failure", catalog.FIRMWARE_STATUS),
        ("update.py", "_camera_latest", catalog.FIRMWARE_LATEST),
        ("update.py", "_camera_state", catalog.FIRMWARE_STATUS),
        ("update.py", "_smart_auto_update", catalog.SMART_AUTO_UPDATE),
        ("update.py", "_smart_downloaded", catalog.CHIME_FW_DOWNLOAD),
        ("update.py", "_smart_downloaded", catalog.SMART_FW_DOWNLOAD),
        ("update.py", "_smart_latest", catalog.SMART_LATEST_FW),
        ("update.py", "_smart_newest", catalog.SMART_LATEST_FW),
        ("update.py", "_smart_percentage", catalog.CHIME_FW_DOWNLOAD),
        ("update.py", "_smart_percentage", catalog.SMART_FW_DOWNLOAD),
        ("update.py", "_smart_status", catalog.CHIME_FW_DOWNLOAD),
        ("update.py", "_smart_status", catalog.SMART_FW_DOWNLOAD),
    }
)

# Seconds Home Assistant waits before it tries a failed setup again for the
# first time, without the random fraction of a second it adds.
FIRST_RETRY: Final = 5


# Fixture of a hub of the SMART family, with the identifiers of the
# temperature and humidity sensor and of the motion sensor paired with it.
SMART_HUB: Final = "hub_h100_klap"
CLIMATE_ID: Final = "1B67CA029492BCC4B53E56ABDCE0F8D4E1C6D2E1"
MOTION_ID: Final = "14BA76C78E2237B20844BA3DF4F8C59BB5D413C2"

# Identifier of a motion sensor paired with the SMART hub while its entry runs.
PAIRED_ID: Final = "5A1E0B4C3D2F1A0B9C8D7E6F5A4B3C2D1E0F9A8B"

# Devices new to the registry the tests of their pace let an entry register
# within the window, one more than the SMART hub pairs at its setup, and the
# constant they patch for it.
ROOM: Final = 3
ROOM_CONSTANT: Final = f"custom_components.{DOMAIN}.hub.CHILD_ADOPTIONS"

# Rounds in which the SMART hub of those tests replaces the copies of its
# motion sensor by new ones, and the copies it lists in each round.
ROUNDS: Final = 4
COPIES: Final = 2

# Hub of the SMART family on the key exchange of older firmware, with every
# kind of sub-GHz device, among which a battery light switch, the sensors of
# how long it was on, and the read behind them.
FULL_HUB: Final = "hub_h100"
PORCH_ID: Final = "4D7A0CD210C36156AFC8A69287AEEC8EA76F1AE4"
USAGE_SENSORS: Final = (
    "sensor.porch_light_usage_today",
    "sensor.porch_light_usage_past_7_days",
    "sensor.porch_light_usage_past_30_days",
)
USAGE_READ: Final = "get_device_usage"

# Switch of the SMART hub, which writes the automatic update setting.
AUTO_UPDATE_SWITCH: Final = "switch.kitchen_hub_automatic_updates"

# Reads a sub-GHz device sends on its own interval, those its hub does not
# list it with.
SLOW_READS: Final = [
    "get_connect_cloud_state",
    "get_fw_download_state",
    "get_latest_fw",
]

# Error code of a method a device of the SMART family does not have.
SMART_NO_SUCH_METHOD: Final = -1002

# Firmware versions the tests of the reload give the device reached directly,
# one after the other, and the member of its identity that holds the
# version, per dialect.
NEW_FIRMWARE: Final = "9.9.9 Build 261222 Rel.12345"
OTHER_FIRMWARE: Final = "9.9.10 Build 270101 Rel.12346"
FIRMWARE_MEMBER: Final = {
    TapoKasaDialect.CAMERA: "sw_version",
    TapoKasaDialect.SMART: "fw_ver",
}

# Debug lines of the client that follow the session of a KLAP device, each
# with its logger and the start of its message: a query attempted again, as
# one that met a lost session is, and the new session opened for it.
SESSION_LINES: Final = {
    "lost": (
        f"{INTEGRATION_LOGGER}.client.protocol",
        "Query not completed by the device",
    ),
    "opened": (f"{INTEGRATION_LOGGER}.client.klap", "KLAP session opened"),
}

# Key of the hub of the camera family, and the identifiers of its registry
# device and of the camera paired with it: the link to the hub, which the
# camera carries besides its own key. The key of the camera, its MAC
# address, keys its entities, and the scope of its repair issues is the
# entry and the device id the hub lists it with.
HUB_KEY: Final = identifier_of(HUB_FIXTURE)[0]
HUB_DEVICE: Final = (DOMAIN, HUB_KEY)
HUB_CAMERA: Final = (DOMAIN, link_identifier(HUB_KEY, HUB_CAMERA_ID))
HUB_CAMERA_KEY: Final = identifier_of(HUB_FIXTURE, HUB_CAMERA_ID)[0]
HUB_CAMERA_SCOPE: Final = entry_scope(ENTRY_ID, HUB_CAMERA_ID)

# Error code a device of the SMART family answers for parameters it refuses.
SMART_REFUSED: Final = -1008

# States of a memory card that raise no repair issue, as the devices spell
# them: those of a card that works, and the empty slot of a device without one.
SOUND_CARD_STATES: Final = ("normal", "full", "formatting", "recording", "offline")

# Settings a camera listed apart has an entity for, by key.
APART_SETTINGS: Final = ("hub_recording", "continuous_recording", "backup_wifi")

# Key of the record the entry keeps of the cameras its hub lists, in the
# storage of Home Assistant, its version, the keys of the cameras the camera
# hub lists apart, their MAC addresses, and the record as the setup of that
# hub writes it.
RECORD: Final = f"{DOMAIN}.{ENTRY_ID}"
RECORD_VERSION: Final = 1
GARDEN_KEY: Final = identifier_of(GENERAL_HUB, GARDEN_APART)[0]
PORCH_KEY: Final = identifier_of(GENERAL_HUB, PORCH_APART)[0]
RECORDED_APART: Final = {
    "products": {
        GARDEN_APART: {"key": GARDEN_KEY, "apart": True},
        PORCH_APART: {"key": PORCH_KEY, "apart": True},
    },
    "inherited": [],
}

# Time after which Home Assistant has stored a change of its registries, until
# when the record of a hub holds the keys of the products it removed entities of.
REGISTRIES_STORED: Final = timedelta(seconds=SAVE_DELAY_LONG + SAVE_DELAY)

# Fixture of an H500 that lists a temperature and humidity sensor in its
# child list, and the identifier of that sensor.
SENSOR_HUB: Final = "hub_h500"
HUB_CLIMATE_ID: Final = "6FA7F723D580C0B3BECDE8A1084E577C2A571C88"

# Loggers of the coordinators of the integration, and of the modules that do a
# part of the work of the one of a hub.
LOGGERS: Final = frozenset(
    f"{INTEGRATION_LOGGER}.{module}"
    for module in ("coordinator", "hub", "placement", "record")
)


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Limit the integration to one platform, whose entities show the outcome."""
    return [Platform.SWITCH]


def _root(entry: ConfigEntry) -> tuple[str, str]:
    """Return the identifier of the registry device of the device of an entry."""
    assert entry.unique_id is not None
    return DOMAIN, entry.unique_id


def _linked(entry: ConfigEntry, device_id: str) -> tuple[str, str]:
    """Return the identifier linking a device to the hub of an entry."""
    assert entry.unique_id is not None
    return DOMAIN, link_identifier(entry.unique_id, device_id)


def _former(
    hass: HomeAssistant,
    entry: ConfigEntry,
    device_id: str = "former",
    key: str | None = None,
    owner: str = ENTRY_ID,
    *,
    camera: bool = False,
) -> dr.DeviceEntry:
    """Register a device linked to the hub of an entry, as an earlier setup left it.

    The registry device of the hub comes first, for the device to be linked
    to it: the device of a hub is found by the key of its entry. A camera
    known by its MAC address is given with it as its key, and the device
    belongs to the entry of the hub unless told, else to that of the camera.
    A device without key that is not said to be a camera is a sub-GHz one, with
    the button that unpairs it.
    """
    registry = dr.async_get(hass)
    hub = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={_root(entry)}
    )
    former = registry.async_get_or_create(
        config_entry_id=owner,
        identifiers={
            _linked(entry, device_id),
            *(() if key is None else [(DOMAIN, key)]),
        },
        connections=None if key is None else {(dr.CONNECTION_NETWORK_MAC, key)},
        via_device_id=hub.id,
    )
    if key is None and not camera:
        give_unpair_button(hass, former)
    return former


def _stored(products: dict[str, tuple[str, bool]]) -> dict[str, Any]:
    """Return a record of the cameras a hub lists, as the storage keeps it.

    Each camera is given by its device id, with its key and whether the hub
    lists it apart.
    """
    return {
        "version": RECORD_VERSION,
        "minor_version": 1,
        "key": RECORD,
        "data": {
            "products": {
                device_id: {"key": key, "apart": apart}
                for device_id, (key, apart) in products.items()
            },
            "inherited": [],
        },
    }


async def _async_refused_removal(
    hass: HomeAssistant, entry: TapoKasaConfigEntry, device_entry: dr.DeviceEntry
) -> HomeAssistantError:
    """Return the error by which the entry refuses the removal of a registry device."""
    with pytest.raises(HomeAssistantError) as refused:
        await async_remove_config_entry_device(hass, entry, device_entry)
    assert refused.value.translation_domain == DOMAIN
    return refused.value


def _encoded(name: str) -> str:
    """Return a name as a device of the SMART family encodes it."""
    return b64encode(name.encode()).decode()


def _relist(
    device: FakeDevice, edit: Callable[[list[JsonObject]], list[JsonObject]]
) -> None:
    """Edit the child list of a hub, with the number of children it announces."""
    device._edit(CHILD_LIST[device.dialect], catalog.CHILD_LIST_KEY, edit)


def _without(device_id: str) -> Callable[[list[JsonObject]], list[JsonObject]]:
    """Return the edit of a child list that leaves one device out."""
    return lambda entries: [
        entry for entry in entries if entry.get("device_id") != device_id
    ]


def _identified(
    earlier: str, later: str
) -> Callable[[list[JsonObject]], list[JsonObject]]:
    """Return the edit of a child list that lists one device under a new identifier."""
    return lambda entries: [
        entry | {"device_id": later} if entry.get("device_id") == earlier else entry
        for entry in entries
    ]


def _listed_apart_with_the_hub_mac(hub: FakeDevice) -> None:
    """Let a camera hub list its first camera apart with the MAC address of the hub."""
    _relist_apart(
        hub,
        lambda entries: [
            entries[0] | {"mac": hub.identity["mac"].lower()},
            *entries[1:],
        ],
    )


def _listed_with_the_hub_mac(hub: FakeDevice) -> None:
    """Let a hub list its camera with the MAC address of the hub itself.

    Some camera hub firmware lists a camera that way, which leaves its
    identifier the only one that tells it apart.
    """
    _relist(
        hub,
        lambda entries: [
            entry | {"mac": hub.identity["mac"]}
            if entry.get("device_id") == HUB_CAMERA_ID
            else entry
            for entry in entries
        ],
    )


def _relist_apart(
    device: FakeDevice, edit: Callable[[list[JsonObject]], list[JsonObject]]
) -> None:
    """Edit the list of the cameras a camera hub lists apart from its child list."""
    device.set(
        catalog.GENERAL_CAMERAS.method,
        catalog.nest(
            *catalog.GENERAL_LIST_PATH,
            value=edit([*general_entries(device.responses)]),
        ),
    )


def _list_apart(device: FakeDevice, *entries: JsonObject) -> None:
    """Make a camera hub announce the component of the cameras it lists apart and list some."""
    components = device.responses["getAppComponentList"]
    assert isinstance(components, dict)
    names = components["app_component"]["app_component_list"]
    if not any(item["name"] == catalog.GENERAL_CAMERAS.component for item in names):
        names.append({"name": catalog.GENERAL_CAMERAS.component, "version": 1})
    device.set(
        catalog.GENERAL_CAMERAS.method,
        catalog.nest(*catalog.GENERAL_LIST_PATH, value=[*entries]),
    )


def _copies(fake_device: FakeDevice, *device_ids: str) -> None:
    """Make the SMART hub list copies of its motion sensor in place of earlier copies.

    The hub keeps listing its own devices. Each copy has one of the
    identifiers given, a MAC address of its own and the components of the
    motion sensor.
    """

    def copied(entries: list[JsonObject], *, mac: bool) -> list[JsonObject]:
        """Return the entries of the own devices, then one copy per identifier."""
        motion = next(entry for entry in entries if entry["device_id"] == MOTION_ID)
        return [
            *(
                entry
                for entry in entries
                if entry["device_id"] in {CLIMATE_ID, MOTION_ID}
            ),
            *(
                motion
                | {"device_id": device_id}
                | ({"mac": f"0200000020{index:02X}"} if mac else {})
                for index, device_id in enumerate(device_ids)
            ),
        ]

    _relist(fake_device, lambda entries: copied(entries, mac=True))
    fake_device._edit(
        COMPONENT_LIST[fake_device.dialect],
        COMPONENT_LIST_KEY,
        lambda entries: copied(entries, mac=False),
    )


def _created(events: list[Event[dr.EventDeviceRegistryUpdatedData]]) -> int:
    """Return how many devices the registry created."""
    return sum(event.data["action"] == "create" for event in events)


def _card(device: FakeDevice, status: str | None) -> None:
    """Make a camera report its memory card in a state, or without any state."""
    answer = device.responses["getSdCardStatus"]
    ((name, card),) = answer["harddisk_manage"]["hd_info"][0].items()
    card = {key: value for key, value in card.items() if key != "status"}
    device.set(
        "getSdCardStatus",
        answer
        | {
            "harddisk_manage": answer["harddisk_manage"]
            | {
                "hd_info": [
                    {name: card | ({} if status is None else {"status": status})}
                ]
            }
        },
    )


def _coordinator_logs(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    """Return the messages the coordinators logged at a level or above."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name in LOGGERS and record.levelno >= level
    ]


def _drop_connection(wire: PassthroughWire, device: FakeDevice, attempts: int) -> None:
    """Make the attempts of the next query break the connection."""
    wire.fail(*[ClientConnectionError()] * attempts)


def _time_out(wire: PassthroughWire, device: FakeDevice, attempts: int) -> None:
    """Make the attempts of the next query run out of time."""
    wire.fail(*[TimeoutError()] * attempts)


def _answer_garbage(wire: PassthroughWire, device: FakeDevice, attempts: int) -> None:
    """Make the next request answered by something that is no answer."""
    wire.fail((200, b"<html></html>"))


def _cross_login(
    wire: PassthroughWire, device: FakeDevice, attempts: int, *, step: WireStep
) -> None:
    """Make another client end the session, then cross the logins that follow.

    Such a client uses the device at the same time: its login ends the
    session, which takes the repeat of a query, and the login that follows
    meets another one.
    """
    wire.expire()
    wire.cross(step, attempts)


def _renamed(device: FakeDevice, name: str, sw_version: str) -> JsonObject:
    """Return the identity answer of a camera renamed and given a new firmware."""
    answer = device.responses["getDeviceInfo"]
    return answer | {
        "device_info": {
            "basic_info": answer["device_info"]["basic_info"]
            | {"device_alias": name, "sw_version": sw_version}
        }
    }


def _running(device: FakeDevice, version: str | None) -> tuple[str, JsonObject]:
    """Return the identity read of a device reached directly and its answer with a firmware.

    A version of None leaves the version out of the answer.
    """
    identity = {
        key: value
        for key, value in (
            device.identity | {FIRMWARE_MEMBER[device.dialect]: version}
        ).items()
        if value is not None
    }
    if device.dialect is TapoKasaDialect.SMART:
        return "get_device_info", identity
    answer = device.responses["getDeviceInfo"]
    return "getDeviceInfo", answer | {
        "device_info": answer["device_info"] | {"basic_info": identity}
    }


def _reload_logs(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the messages the integration logged about the reloads of its entries."""
    return [
        message
        for message in _package_logs(caplog, logging.INFO)
        if message.startswith("Reloading ")
    ]


def _refuse_identity(wire: PassthroughWire, device: FakeDevice, attempts: int) -> None:
    """Make the device refuse the next read of its identity, then answer it again.

    A second refusal finds the answers of the first one in place, the last of
    them being the identity the device answers with.
    """
    answer = device.responses["getDeviceInfo"]
    device.set(
        "getDeviceInfo", [REFUSED, answer[-1] if isinstance(answer, list) else answer]
    )


def _package_logs(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    """Return the messages the integration and its client logged at a level or above."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith(INTEGRATION_LOGGER) and record.levelno >= level
    ]


def _session_lines(caplog: pytest.LogCaptureFixture, start: int) -> list[str]:
    """Return the session lines of the client logged at debug level from a record on."""
    return [
        line
        for record in caplog.records[start:]
        for line, (logger, message) in SESSION_LINES.items()
        if record.name == logger
        and record.levelno == logging.DEBUG
        and record.getMessage().startswith(message)
    ]


def _never_answered(*_: object) -> JsonObject:
    """Run out of time instead of answering, as a device out of reach does."""
    raise TimeoutError


def _held_reads(value: object) -> Iterator[TapoKasaQuery]:
    """Yield the reads a value of the catalogue is or holds."""
    match value:
        case TapoKasaQuery():
            yield value
        case dict():
            for item in (*value.keys(), *value.values()):
                yield from _held_reads(item)
        case tuple() | list() | set() | frozenset():
            for item in value:
                yield from _held_reads(item)


def _listened(func: ast.expr) -> bool:
    """Tell whether a call builds an entity description, whose read is listened to."""
    match func:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            return name.endswith("EntityDescription") or name == "replace"
    return False


def _read_uses(path: Path) -> set[tuple[str, str | None, TapoKasaQuery]]:
    """Return the reads a module names beyond the reads its descriptions listen with.

    Each comes with the module and the function that names it, None at
    module level.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skipped = {
        id(keyword.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _listened(node.func)
        for keyword in node.keywords
        if keyword.arg == "query"
    } | {
        id(node)
        for statement in tree.body
        if isinstance(statement, ast.AnnAssign)
        and isinstance(statement.target, ast.Name)
        and statement.target.id in UNSCANNED_DECLARATIONS
        for node in ast.walk(statement)
    }
    uses: set[tuple[str, str | None, TapoKasaQuery]] = set()

    def visit(node: ast.AST, function: str | None) -> None:
        """Collect the reads a node names, inside a function or not."""
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, child.name)
                continue
            if (
                isinstance(child, ast.Attribute)
                and isinstance(child.value, ast.Name)
                and child.value.id == "catalog"
                and id(child) not in skipped
            ):
                uses.update(
                    (path.name, function, query)
                    for query in _held_reads(getattr(catalog, child.attr))
                )
            visit(child, function)

    visit(tree, None)
    return uses


@pytest.mark.parametrize(
    ("err", "key", "placeholders", "delay", "refused"),
    [
        (
            TapoKasaLockoutError(seconds=SUSPENSION),
            "login_suspended",
            {"minutes": "29"},
            SUSPENSION,
            False,
        ),
        (
            TapoKasaLockoutError(),
            "login_suspended",
            {"minutes": "30"},
            LOCKOUT_DELAY,
            False,
        ),
        (
            TapoKasaAuthError(code=-60502, method="login"),
            "invalid_auth",
            {},
            None,
            True,
        ),
        (
            TapoKasaChildOfflineError(method="setLedStatus"),
            "child_offline",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=REFUSED, method="setLedStatus"),
            "method_refused",
            {"method": "setLedStatus", "code": str(REFUSED)},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=-64303, method="motorMove"),
            "motor_busy",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=-52409, method="formatSdCard"),
            "sd_card_missing",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=-71114, method="formatSdCard"),
            "sd_card_missing",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=-71115, method="formatSdCard"),
            "sd_card_loading",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=-64304, method="motorMove"),
            "motor_end_stop",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=-64336, method="motorMove"),
            "motor_masked_area",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=-64302, method="motorMoveToPreset"),
            "preset_not_found",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=-64321, method="motorMoveToPreset"),
            "preset_not_found",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=-64306, method="addMotorPostion"),
            "presets_full",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=-64324, method="setLedStatus"),
            "privacy_mode_on",
            {},
            None,
            False,
        ),
        (
            TapoKasaDeviceError(code=72102, method="playQuickResp"),
            "quick_response_unknown",
            {},
            None,
            False,
        ),
        (
            TapoKasaMethodError(code=NO_SUCH_METHOD, method="getLensMaskConfig"),
            "unsupported_setting",
            {},
            None,
            False,
        ),
        (
            TapoKasaInvalidParamsError(code=REFUSED, method="setLedStatus"),
            "invalid_params",
            {"method": "setLedStatus"},
            None,
            False,
        ),
        (
            TapoKasaInvalidParamsError(code=REFUSED),
            "request_refused",
            {"code": str(REFUSED)},
            None,
            False,
        ),
        (
            TapoKasaChildFailureError(code=-1301, method="control_child"),
            "child_failure",
            {"method": "control_child"},
            None,
            False,
        ),
        (
            TapoKasaRetryableError(code=-40401),
            "request_refused",
            {"code": "-40401"},
            None,
            False,
        ),
        (
            TapoKasaCrossedLoginError(method="login"),
            "login_crossed",
            {},
            None,
            False,
        ),
        (TapoKasaConnectionError(), "cannot_connect", {}, None, False),
        (TapoKasaTimeoutError(), "cannot_connect", {}, None, False),
        (TapoKasaOtherDeviceError(), "unexpected_device", {}, None, False),
        (TapoKasaStreamBusyError(), "stream_busy", {}, None, False),
        (TapoKasaStreamLockedError(), "stream_locked", {}, None, False),
        (TapoKasaNoPictureError(), "stream_no_picture", {}, None, False),
        (TapoKasaResponseError(), "invalid_response", {}, None, False),
        (
            TapoKasaCompatibilityError(),
            "third_party_compatibility",
            {},
            None,
            False,
        ),
        (
            TapoKasaUnsupportedError(scheme="tpap"),
            "unsupported_device",
            {},
            None,
            False,
        ),
        (TapoKasaError(), "request_failed", {}, None, False),
    ],
)
def test_error_translation(
    err: TapoKasaError,
    key: str,
    placeholders: dict[str, str],
    delay: int | None,
    refused: bool,
) -> None:
    """Test how each failure of the client is translated and handled."""
    assert error_translation(err) == {
        "translation_domain": DOMAIN,
        "translation_key": key,
        "translation_placeholders": placeholders,
    }
    assert {
        field for _, field, _, _ in Formatter().parse(MESSAGES[key]["message"]) if field
    } == set(placeholders)
    assert lockout_delay(err) == delay
    assert credentials_refused(err) is refused


@pytest.mark.parametrize(
    ("err", "interval", "delay"),
    [
        pytest.param(TapoKasaCrossedLoginError(), timedelta(0), 30, id="setup"),
        pytest.param(TapoKasaCrossedLoginError(), HUB_UPDATE_INTERVAL, 30, id="hub"),
        pytest.param(TapoKasaCrossedLoginError(), UPDATE_INTERVAL, 30, id="mains"),
        pytest.param(
            TapoKasaCrossedLoginError(), BATTERY_UPDATE_INTERVAL, None, id="battery"
        ),
        pytest.param(
            TapoKasaLockoutError(seconds=300),
            BATTERY_UPDATE_INTERVAL,
            300,
            id="lockout",
        ),
        pytest.param(TapoKasaSessionLostError(), timedelta(0), None, id="session_lost"),
        pytest.param(TapoKasaConnectionError(), timedelta(0), None, id="connection"),
    ],
)
def test_retry_delay(
    err: TapoKasaError, interval: timedelta, delay: int | None
) -> None:
    """Test the wait each failure asks for before another attempt.

    A crossed login never brings the next attempt forward: a battery powered
    device keeps its longer interval.
    """
    assert retry_delay(err, interval.total_seconds()) == delay


@pytest.mark.parametrize(
    ("fixture_name", "intervals"),
    [
        (
            HUB_FIXTURE,
            {
                "Hallway hub": HUB_UPDATE_INTERVAL,
                "Garden camera": BATTERY_UPDATE_INTERVAL,
                "Cellar sensor": BATTERY_UPDATE_INTERVAL,
            },
        ),
        (
            SMART_HUB,
            {
                "Kitchen hub": HUB_UPDATE_INTERVAL,
                "Kitchen climate": BATTERY_UPDATE_INTERVAL,
                "Stairs motion": BATTERY_UPDATE_INTERVAL,
            },
        ),
        ("hub_h200_empty", {"Basement hub": UPDATE_INTERVAL}),
        (
            GENERAL_HUB,
            {
                "Hallway base": UPDATE_INTERVAL,
                "Garden camera": BATTERY_UPDATE_INTERVAL,
                "Porch camera": BATTERY_UPDATE_INTERVAL,
            },
        ),
        (DEFAULT_FIXTURE, {"Living room camera": UPDATE_INTERVAL}),
    ],
)
async def test_update_intervals(
    init_integration: TapoKasaConfigEntry, intervals: dict[str, timedelta]
) -> None:
    """Test that a hub that relays for sub-GHz devices is read the most often.

    The battery powered and sub-GHz devices are read the least often, and so
    are the cameras a hub lists apart, which read nothing themselves. The
    coordinator of the device reached directly comes first.
    """
    runtime = init_integration.runtime_data
    root, *children = runtime.coordinators.values()

    assert root.device is runtime.device
    assert root.hub is None
    assert all(child.hub is root for child in children)
    assert {
        coordinator.name: coordinator.update_interval
        for coordinator in runtime.coordinators.values()
    } == intervals


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_refreshes_asked_for_wait_for_their_turn(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
) -> None:
    """Test which refreshes of a paired camera wait behind another slow read of the hub.

    A scheduled refresh may leave the camera for its next turn, while a
    refresh an entity runs, or a ring requests, needs the state at once and
    waits for its turn.
    """
    camera = init_integration.runtime_data.coordinators[HUB_CAMERA_ID]
    interval = camera.update_interval
    assert interval is not None

    with patch.object(
        camera.device, "async_refresh", wraps=camera.device.async_refresh
    ) as refresh:
        await advance(hass, freezer, interval)
        await camera.async_refresh()
        await camera.async_request_refresh()
        await advance(hass, freezer, interval)

    assert [call.kwargs["wait"] for call in refresh.call_args_list] == [
        False,
        True,
        True,
        False,
    ]


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_refresh_out_of_turn_counts_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
) -> None:
    """Test a scheduled refresh of a paired camera whose turn at the hub came late.

    It read nothing, so the data, the failures counted and the availability
    stay as they were. A camera whose latest refresh failed has its next
    refresh wait for its turn, so that it never becomes available again
    without an answer.
    """
    camera = init_integration.runtime_data.coordinators[HUB_CAMERA_ID]
    interval = camera.update_interval
    assert interval is not None
    data, camera.failures = camera.data, 1

    with patch.object(
        camera.device, "async_refresh", side_effect=TapoKasaDroppedError
    ) as refresh:
        await advance(hass, freezer, interval)

    assert refresh.call_args.kwargs["wait"] is False
    assert camera.data is data
    assert camera.failures == 1
    assert camera.last_update_success

    camera.last_update_success = False
    with patch.object(
        camera.device, "async_refresh", wraps=camera.device.async_refresh
    ) as refresh:
        await advance(hass, freezer, interval)

    assert refresh.call_args.kwargs["wait"] is True
    assert camera.last_update_success
    assert camera.failures == 0


def _silent_once(device: TapoKasaDevice) -> AbstractContextManager[object]:
    """Leave the next request to a device without an answer within the context."""
    transport = device.protocol.transport
    return patch.object(
        transport,
        "async_send",
        wraps=transport.async_send,
        side_effect=chain([TapoKasaTimeoutError], repeat(DEFAULT)),
    )


async def test_recovery_told(init_integration: TapoKasaConfigEntry) -> None:
    """Test that the listeners of the recoveries are told of each of them, once.

    A single failed refresh counts, although the readings are kept through it, and
    so does a read the device only answered when it was repeated.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    told: list[int] = []
    remove = coordinator.async_listen_recovery(lambda: told.append(len(told)))

    await coordinator.async_refresh()
    assert not told

    for missed in (1, 3):
        with missed_refresh(coordinator):
            for _ in range(missed):
                await coordinator.async_refresh()
        for _ in range(2):
            await coordinator.async_refresh()
    assert told == [0, 1]

    with _silent_once(coordinator.device):
        await coordinator.async_refresh()
    assert coordinator.last_update_success
    await coordinator.async_refresh()
    assert told == [0, 1, 2]

    remove()
    with missed_refresh(coordinator):
        await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert told == [0, 1, 2]


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_hub_interval_follows_children(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera hub that no longer relays for any sub-GHz device.

    It is read like any mains powered device once the sensor is removed.
    """
    runtime = init_integration.runtime_data
    root = runtime.coordinators[runtime.device.info.device_id]
    assert runtime.coordinators[HUB_CAMERA_ID].device.info.device_id == HUB_CAMERA_ID
    assert runtime.coordinators[HUB_SENSOR_ID].device.info.device_id == HUB_SENSOR_ID
    _relist(fake_device, _without(HUB_SENSOR_ID))

    for _ in range(CHILD_REMOVAL_LISTS):
        assert root.update_interval == HUB_UPDATE_INTERVAL
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert HUB_SENSOR_ID not in runtime.coordinators
    assert root.update_interval == UPDATE_INTERVAL


@pytest.mark.parametrize(
    ("fail", "attempts", "key", "delay"),
    [
        (_drop_connection, (ATTEMPTS, ATTEMPTS), "cannot_connect", None),
        # The session opened again after a timeout has served no query when
        # the next refresh runs out of time, so that refresh makes one attempt.
        (_time_out, (ATTEMPTS, 1), "cannot_connect", None),
        (_answer_garbage, (1, 1), "invalid_response", None),
        (_refuse_identity, (1, 1), "invalid_params", None),
        *(
            pytest.param(
                partial(_cross_login, step=step),
                (1, 1),
                "login_crossed",
                UPDATE_INTERVAL.total_seconds(),
                id=f"login_crossed_at_its_{step.name.lower()}",
            )
            for step in WireStep
        ),
    ],
)
@pytest.mark.parametrize(
    "late", [timedelta(0), timedelta(seconds=1)], ids=["on_time", "late"]
)
async def test_update_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    fail: Callable[[PassthroughWire, FakeDevice, int], None],
    attempts: tuple[int, int],
    key: str,
    delay: float | None,
    late: timedelta,
) -> None:
    """Test failed refreshes in a row, then the one after them that succeeds.

    The first failure keeps the readings and is only logged at debug level,
    whether the refresh starts on time or somewhat late, as Home Assistant
    starts it; the second one makes the entities unavailable. Each refresh
    fails on exactly the attempts it makes, so that the one after them finds
    the device answering.
    """
    caplog.set_level(logging.DEBUG, logger=INTEGRATION_LOGGER)
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    first, second = attempts

    fail(camera_wire, fake_device, first)
    await advance(hass, freezer, UPDATE_INTERVAL + late)
    assert coordinator.last_update_success
    assert isinstance(coordinator.last_exception, TapoKasaError)
    assert coordinator.failures == 1
    assert hass.states.get("switch.living_room_camera_led").state == STATE_ON
    assert any(
        message.startswith("Keeping the last readings of Living room camera through")
        for message in _coordinator_logs(caplog, logging.DEBUG)
    )
    assert not _coordinator_logs(caplog, logging.WARNING)

    fail(camera_wire, fake_device, second)
    await advance(hass, freezer)
    assert not coordinator.last_update_success
    assert coordinator.failures == 2
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_domain == DOMAIN
    assert coordinator.last_exception.translation_key == key
    assert coordinator.last_exception.retry_after == delay
    assert hass.states.get("switch.living_room_camera_led").state == STATE_UNAVAILABLE
    assert len(_coordinator_logs(caplog, logging.ERROR)) == 1

    await advance(hass, freezer)
    assert coordinator.last_update_success
    assert coordinator.failures == 0
    assert hass.states.get("switch.living_room_camera_led").state == STATE_ON
    assert not flow_sources(hass)


@pytest.mark.parametrize(
    ("age", "state"),
    [
        (2 * UPDATE_INTERVAL, STATE_ON),
        (2 * UPDATE_INTERVAL + timedelta(seconds=1), STATE_UNAVAILABLE),
    ],
    ids=["within_two_intervals", "beyond"],
)
async def test_failure_long_after_last_success(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
    age: timedelta,
    state: str,
) -> None:
    """Test that a failure after a long silence makes the entities unavailable at once.

    The readings of the latest successful refresh are too old to be shown
    once they date back more than two refresh intervals.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    _drop_connection(camera_wire, FakeDevice(), ATTEMPTS)

    await advance(hass, freezer, age)

    assert coordinator.failures == 1
    assert hass.states.get("switch.living_room_camera_led").state == state


@pytest.mark.parametrize(
    ("credential", "value"),
    [
        pytest.param("username", "other", id="account_name"),
        pytest.param("hashed", sha256_hex("new-password", upper=True), id="password"),
    ],
)
async def test_refused_credentials_start_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
    credential: str,
    value: str,
) -> None:
    """Test a device that no longer lets the account in, after a single request.

    A device whose password changed proves the new one in its challenge.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    setattr(camera_wire, credential, value)
    camera_wire.expire()
    logins = len(camera_wire.logins)

    await advance(hass, freezer)
    await advance(hass, freezer)

    assert isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    assert coordinator.last_exception.translation_key == "invalid_auth"
    assert flow_sources(hass) == [SOURCE_REAUTH]
    assert len(camera_wire.logins) == logins + 1


@pytest.mark.parametrize("fixture_name", [DEFAULT_FIXTURE, HUB_FIXTURE])
async def test_refused_credentials_stop_every_login(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test that a refusal of the credentials is the last login the device receives.

    The device and the devices a hub pairs share its connection: whichever
    of them is polled next, nothing logs in again, and a single
    reauthentication flow starts.
    """
    camera_wire.username = "other"
    camera_wire.expire()
    logins = len(camera_wire.logins)

    for _ in range(4):
        await advance(hass, freezer, UPDATE_INTERVAL)
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)

    assert len(camera_wire.logins) == logins + 1
    assert flow_sources(hass) == [SOURCE_REAUTH]


async def test_suspended_logins_delay_next_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test that the device is left alone until it accepts logins again.

    A repair issue tells how long logins are suspended meanwhile, and the
    first successful refresh deletes it.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    camera_wire.blocked = SUSPENSION
    camera_wire.expire()

    await advance(hass, freezer)
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_key == "login_suspended"
    assert coordinator.last_exception.translation_placeholders == {"minutes": "29"}
    assert coordinator.last_exception.retry_after == SUSPENSION
    assert not flow_sources(hass)
    issue = issue_registry.async_get_issue(DOMAIN, f"device_locked_{ENTRY_ID}")
    assert issue is not None
    assert issue.translation_key == "device_locked"
    assert issue.translation_placeholders == {
        "name": "Living room camera",
        "minutes": "29",
    }
    assert issue.severity is ir.IssueSeverity.ERROR
    assert not issue.is_fixable

    camera_wire.blocked = 0
    with patch.object(
        coordinator.device, "async_refresh", wraps=coordinator.device.async_refresh
    ) as refresh:
        await advance(hass, freezer, timedelta(seconds=SUSPENSION) - UPDATE_INTERVAL)
        refresh.assert_not_awaited()
        await advance(hass, freezer)
        refresh.assert_awaited_once()
    assert coordinator.last_update_success
    assert issue_registry.async_get_issue(DOMAIN, f"device_locked_{ENTRY_ID}") is None


async def test_suspension_of_unknown_length_during_another(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test a refresh refused without a duration while another lockout is known.

    Another login of the device, such as the one of a reconfiguration, was
    told a lockout of five minutes, and the request of the session already
    open is then refused without telling for how long. The refresh is
    delayed and the repair issue tells the minutes of the suspension the
    client keeps, not the delay it assumes for a lockout of unknown length.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    transport = init_integration.runtime_data.device.protocol.transport
    suspend(
        transport._session,
        transport._origin,
        TapoKasaLockoutError(seconds=300, code=-40404),
    )
    camera_wire.fail((200, {"error_code": -40404}))

    await coordinator.async_refresh()

    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_placeholders == {"minutes": "5"}
    assert coordinator.last_exception.retry_after == 300
    issue = issue_registry.async_get_issue(DOMAIN, f"device_locked_{ENTRY_ID}")
    assert issue is not None
    assert issue.translation_placeholders == {
        "name": "Living room camera",
        "minutes": "5",
    }


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_suspended_logins_outlast_child_refreshes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
) -> None:
    """Test that the repair issue of suspended logins waits for the hub itself.

    A sub-GHz device none of whose reads is due sends nothing at its
    refresh, which succeeds without telling whether the hub accepts logins
    again: the issue stays until a refresh of the hub succeeds.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]
    sensor = runtime.coordinators[HUB_SENSOR_ID]
    issue_id = f"device_locked_{ENTRY_ID}"
    await sensor.async_refresh()
    assert fake_device.children[HUB_SENSOR_ID].requests()
    camera_wire.blocked = SUSPENSION
    camera_wire.expire()

    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert not hub.last_update_success
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    sent = len(fake_device.wire)
    await sensor.async_refresh()
    assert sensor.last_update_success
    assert len(fake_device.wire) == sent
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    camera_wire.blocked = 0
    await advance(hass, freezer, timedelta(seconds=SUSPENSION))
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert hub.last_update_success
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_suspended_logins_end_for_hub_and_camera(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test a hub and a camera it relays that wake around the end of a suspension.

    Both wait for the seconds left, rounded up, and wake at different moments
    of the same second. The one that wakes before the end sends nothing and
    does not put the end off: the first to wake after it logs in, for both.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]
    camera = runtime.coordinators[HUB_CAMERA_ID]
    camera_wire.blocked = SUSPENSION
    camera_wire.expire()
    await hub.async_refresh()
    await camera.async_refresh()
    logins = len(camera_wire.logins)
    camera_wire.blocked = 0

    freezer.tick(SUSPENSION - 0.3)
    await hub.async_refresh()
    assert isinstance(hub.last_exception, UpdateFailed)
    assert hub.last_exception.translation_key == "login_suspended"
    assert hub.last_exception.retry_after == 1
    assert len(camera_wire.logins) == logins

    freezer.tick(0.5)
    await camera.async_refresh()
    await hub.async_refresh()
    assert camera.last_update_success
    assert hub.last_update_success
    # One login takes two requests: one for the challenge, one that answers it.
    assert len(camera_wire.logins) == logins + 2
    assert issue_registry.async_get_issue(DOMAIN, f"device_locked_{ENTRY_ID}") is None


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_crossed_logins_space_the_refreshes_of_a_hub(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test a hub read every few seconds while another client crosses its logins.

    The first failed refresh keeps the readings and the interval. Each later
    one leaves the hub alone for half a minute, so that its logins do not add
    up to a suspension, until one goes through.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]
    camera_wire.expire()
    camera_wire.cross(WireStep.DIGEST, 3)
    logins = len(camera_wire.logins)

    # One login takes two requests, and the lost session took the repeat. A
    # refresh may start a second early, as Home Assistant counts its interval
    # from the start of the current second.
    for wait, sent in ((5, 2), (5, 4), (28, 4), (3, 6), (28, 6), (3, 8)):
        await advance(hass, freezer, timedelta(seconds=wait))
        assert len(camera_wire.logins) == logins + sent

    assert hub.last_update_success
    assert hub.update_interval == HUB_UPDATE_INTERVAL
    assert not flow_sources(hass)


async def test_changed_login_scheme_reloads_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test a device whose firmware replaced the login scheme while it ran."""
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    camera_wire.spake_only = True
    camera_wire.expire()

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await advance(hass, freezer)
        await advance(hass, freezer)

    reload.assert_called_once_with(ENTRY_ID)
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_key == "unsupported_device"
    assert not coordinator.last_update_success


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_compatibility_turned_off_reloads_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    wire: KlapWire,
) -> None:
    """Test a hub whose third-party compatibility was turned off while it ran.

    The entry is reloaded once, which identifies the hub again, and the
    account is not asked for again.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]
    wire.refusal = HTTPStatus.FORBIDDEN
    wire.expire()

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    reload.assert_called_once_with(ENTRY_ID)
    assert isinstance(hub.last_exception, UpdateFailed)
    assert hub.last_exception.translation_key == "third_party_compatibility"
    assert not hub.last_update_success
    assert not runtime.coordinators[CLIMATE_ID].online
    assert not flow_sources(hass)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_child_failure_reloads_entry_once(
    hass: HomeAssistant, init_integration: TapoKasaConfigEntry
) -> None:
    """Test that a login scheme refused through any device reloads the entry once.

    The first device that meets it, a child of the hub, has the entry
    reloaded, and none of those that meet it next, the hub included. The same
    refusals met while the entry is set up reload nothing.
    """
    coordinators = init_integration.runtime_data.coordinators
    *children, hub = reversed(coordinators.values())
    assert all(child.hub is hub for child in children)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        init_integration.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
        for coordinator in (*children, hub):
            coordinator.async_handle_failure(TapoKasaCompatibilityError())
            coordinator.async_handle_failure(TapoKasaUnsupportedError(scheme="tpap"))
        reload.assert_not_called()

        init_integration.mock_state(hass, ConfigEntryState.LOADED)
        for coordinator in (*children, hub):
            coordinator.async_handle_failure(TapoKasaCompatibilityError())
            reload.assert_called_once_with(ENTRY_ID)
            coordinator.async_handle_failure(TapoKasaUnsupportedError(scheme="tpap"))
            coordinator.async_handle_failure(TapoKasaConnectionError())

    reload.assert_called_once_with(ENTRY_ID)


def _refuse_logins(
    wire: KlapWire | PassthroughWire | TpapWire, *, refused: bool = True
) -> None:
    """Make a device refuse its next login, or take the logins again.

    A KLAP hub refuses the handshake as when its third-party compatibility
    is off, a device of the camera HTTPS channel only takes the SPAKE2+
    login, as after a firmware update, and one of that login turns a single
    register down, as while its third-party compatibility is not applied. A
    device that starts refusing forgets the session of the client, as when
    another client takes the few sessions it keeps.
    """
    match wire:
        case KlapWire():
            wire.refusal = HTTPStatus.FORBIDDEN if refused else None
        case PassthroughWire():
            wire.spake_only = refused
        case TpapWire() if refused:
            wire.script(REGISTER, {"error_code": CODE_MISSING_PARAMS})
    if refused:
        wire.expire()


async def _refused_from(
    change: Callable[[], None], child: bool, coordinator: TapoKasaCoordinator
) -> None:
    """Change the device as a first refresh starts, then run that refresh.

    The device changes at the first refresh of the root, or with child at
    that of each device paired with the hub, which follows the first refresh
    of the root.
    """
    if (coordinator.hub is not None) is child:
        change()
    await DataUpdateCoordinator.async_config_entry_first_refresh(coordinator)


@pytest.mark.usefixtures("log_hunt")
@pytest.mark.parametrize(
    ("fixture_name", "encryption", "child", "reason"),
    [
        pytest.param(
            DEFAULT_FIXTURE,
            TapoKasaEncryption.PASSTHROUGH,
            False,
            "unsupported_device",
            id="scheme",
        ),
        pytest.param(
            SMART_HUB,
            TapoKasaEncryption.KLAP,
            False,
            "third_party_compatibility",
            id="compatibility",
        ),
        pytest.param(
            HUB_FIXTURE,
            TapoKasaEncryption.PASSTHROUGH,
            True,
            "unsupported_device",
            id="child-scheme",
        ),
        pytest.param(
            HUB_FIXTURE,
            TapoKasaEncryption.TPAP,
            True,
            "third_party_compatibility",
            id="child-compatibility",
        ),
    ],
)
async def test_login_refused_during_setup_reloads_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    wire: KlapWire | PassthroughWire | TpapWire,
    child: bool,
    reason: str,
) -> None:
    """Test a device that takes the login of the setup, then refuses the next one.

    The refusal meets the first refresh of the device, or with child that of
    a camera paired with the hub, after that of the hub, since the camera
    logs in on the connection of the hub. Either fails the setup, which Home
    Assistant tries again after its wait rather than at once: no reload is
    scheduled nor logged. The setup tried again once the device takes the
    logins again sets the entry up, every device read.
    """
    caplog.set_level(logging.INFO, logger=INTEGRATION_LOGGER)
    mock_config_entry.add_to_hass(hass)
    states = entered_states(mock_config_entry)
    failed = [ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.SETUP_RETRY]

    with (
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
        patch("homeassistant.config_entries.randint", return_value=0),
    ):
        with patch.object(
            TapoKasaCoordinator,
            "async_config_entry_first_refresh",
            autospec=True,
            side_effect=partial(_refused_from, partial(_refuse_logins, wire), child),
        ):
            await hass.config_entries.async_setup(ENTRY_ID)
            await hass.async_block_till_done()
        runtime = mock_config_entry.runtime_data
        assert (
            runtime.coordinators[runtime.device.info.device_id].last_update_success
            is child
        )
        assert states == failed
        assert mock_config_entry.error_reason_translation_key == reason

        _refuse_logins(wire, refused=False)
        await advance(hass, freezer, timedelta(seconds=FIRST_RETRY - 1))
        assert states == failed
        await advance(hass, freezer, timedelta(seconds=1))

    reload.assert_not_called()
    assert states == [
        *failed,
        ConfigEntryState.SETUP_IN_PROGRESS,
        ConfigEntryState.LOADED,
    ]
    assert all(
        coordinator.last_update_success
        for coordinator in mock_config_entry.runtime_data.coordinators.values()
    )
    assert not _reload_logs(caplog)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_child_removed_then_listed_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera the hub stops listing, then lists again, without a reload.

    It goes out of reach at the first list without it and leaves the entry
    with its entities after enough lists in a row, its registry device kept
    without the hub as the device of a camera is. Listed again, it comes
    back with its entities on that device.
    """
    caplog.set_level(logging.INFO, logger=INTEGRATION_LOGGER)
    coordinators = init_integration.runtime_data.coordinators
    hub = coordinators[init_integration.runtime_data.device.info.device_id]
    listing = fake_device.responses["getChildDeviceList"]
    signals: list[None] = []
    async_dispatcher_connect(
        hass,
        SIGNAL_NEW_DEVICE.format(ENTRY_ID),
        callback(lambda: signals.append(None)),
    )
    _relist(fake_device, _without(HUB_CAMERA_ID))

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        for _ in range(CHILD_REMOVAL_LISTS - 1):
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)
            assert not coordinators[HUB_CAMERA_ID].online
            assert (
                hass.states.get("switch.garden_camera_led").state == STATE_UNAVAILABLE
            )
        assert not signals
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

        assert init_integration.state is ConfigEntryState.LOADED
        assert HUB_CAMERA_ID not in coordinators
        kept = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
        assert kept is not None
        assert kept.via_device_id is None
        assert hass.states.get("switch.garden_camera_led") is None
        assert hass.states.get("switch.hallway_hub_led").state == STATE_ON
        assert signals == [None]
        assert (
            _coordinator_logs(caplog, logging.INFO).count(
                "Garden camera is out of reach of Hallway hub"
            )
            == 1
        )
        assert (
            "Letting Garden camera go, which Hallway hub no longer lists"
            in _coordinator_logs(caplog, logging.INFO)
        )

        fake_device.set("getChildDeviceList", listing)
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    reload.assert_not_called()
    camera = coordinators[HUB_CAMERA_ID]
    assert camera.hub is hub
    assert [*coordinators][0] == hub.device.info.device_id
    assert signals == [None, None]
    hub_entry = device_registry.async_get_device_by_identifier(HUB_DEVICE, ENTRY_ID)
    camera_entry = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    assert camera_entry.id == kept.id
    assert camera_entry.via_device_id == hub_entry.id
    assert hass.states.get("switch.garden_camera_led").state == STATE_ON


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_unread_children_do_not_reload_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a hub which fails to list its cameras keeps the ones it had."""
    fake_device.set("getChildDeviceList", NO_SUCH_METHOD)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await advance(hass, freezer)

    reload.assert_not_called()
    assert hass.states.get("switch.garden_camera_led").state == STATE_ON


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_registry_follows_identity(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a new name or firmware shows on the device page at the next read.

    The new firmware of the hub also schedules the reload of the entry, left
    out here so that the camera is read at its own pace.
    """
    hub, camera = HUB_DEVICE, HUB_CAMERA
    child = fake_device.children[HUB_CAMERA_ID]
    fake_device.set("getDeviceInfo", _renamed(fake_device, "Attic hub", "1.4.0"))
    child.set("getDeviceInfo", _renamed(child, "Porch camera", "1.3.0"))

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await advance(hass, freezer)
    reload.assert_called_once_with(ENTRY_ID)
    hub_entry = device_registry.async_get_device_by_identifier(hub, ENTRY_ID)
    assert (hub_entry.name, hub_entry.sw_version) == ("Attic hub", "1.4.0")
    camera_entry = device_registry.async_get_device_by_identifier(camera, ENTRY_ID)
    assert camera_entry.sw_version == "1.2.9 Build 20250310 rel.48211"

    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    camera_entry = device_registry.async_get_device_by_identifier(camera, ENTRY_ID)
    assert (camera_entry.name, camera_entry.sw_version) == ("Porch camera", "1.3.0")
    assert camera_entry.via_device_id == hub_entry.id


@pytest.mark.parametrize(
    ("name", "name_by_user", "shown"),
    [
        pytest.param("Porch", "Back gate", "Back gate", id="user"),
        pytest.param("Porch", None, "Porch", id="registry"),
        pytest.param(None, None, "Reported", id="default"),
    ],
)
async def test_shown_name(
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    name: str | None,
    name_by_user: str | None,
    shown: str,
) -> None:
    """Test that a device shows the name the user gave it, then its registry name."""
    device = device_registry.async_get_device_by_identifier(
        _root(init_integration), init_integration.entry_id
    )
    assert device is not None
    assert (
        shown_name(
            device_registry.async_update_device(
                device.id, name=name, name_by_user=name_by_user
            ),
            "Reported",
        )
        == shown
    )


def test_shown_name_without_device() -> None:
    """Test that a device missing from the registry shows the default."""
    assert shown_name(None, "Reported") == "Reported"
    assert shown_name(None) == "a device without a name"


@pytest.mark.usefixtures("log_hunt")
@pytest.mark.parametrize(
    "fixture_name",
    [DEFAULT_FIXTURE, "doorbell_d225", "chime_d100c", SMART_HUB, HUB_FIXTURE],
)
async def test_new_firmware_reloads_entry_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a device reached directly that runs a new firmware reloads its entry once.

    The same firmware read again reloads nothing, and neither does the new
    firmware the reloaded entry reads at its connection. The log names both
    versions.
    """
    caplog.set_level(logging.INFO, logger=INTEGRATION_LOGGER)
    runtime = init_integration.runtime_data
    installed = runtime.device.info.sw_version
    interval = runtime.coordinators[runtime.device.info.device_id].update_interval
    assert installed is not None
    assert interval is not None

    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        wraps=hass.config_entries.async_schedule_reload,
    ) as reload:
        await advance(hass, freezer, interval)
        reload.assert_not_called()

        fake_device.set(*_running(fake_device, NEW_FIRMWARE))
        await advance(hass, freezer, interval)
        await advance(hass, freezer, interval)

    reload.assert_called_once_with(ENTRY_ID)
    assert init_integration.state is ConfigEntryState.LOADED
    assert init_integration.runtime_data is not runtime
    assert init_integration.runtime_data.device.info.sw_version == NEW_FIRMWARE
    assert _reload_logs(caplog) == [
        f"Reloading {init_integration.title} because its firmware changed from "
        f"{installed} to {NEW_FIRMWARE}"
    ]


def _hybrid(device: FakeDevice, power_mode: str | None) -> None:
    """Make a fake doorbell a hybrid one, with a battery, in a power mode.

    A power mode of None leaves the mode out of the identity, as a doorbell
    that runs on its battery answers.
    """
    components = device.responses["getAppComponentList"]
    assert isinstance(components, dict)
    names = components["app_component"]["app_component_list"]
    if all(item["name"] != "battery" for item in names):
        names.append({"name": "battery", "version": 3})
    _set_power_mode(device, power_mode)


def _set_power_mode(device: FakeDevice, power_mode: str | None) -> None:
    """Set the power mode and the battery level a fake doorbell reports."""
    answer = device.responses["getDeviceInfo"]
    assert isinstance(answer, dict)
    basic = {
        key: value
        for key, value in answer["device_info"]["basic_info"].items()
        if key != "power_mode"
    } | {"battery_percent": 90}
    device.set(
        "getDeviceInfo",
        answer
        | {
            "device_info": answer["device_info"]
            | {
                "basic_info": basic
                | ({} if power_mode is None else {"power_mode": power_mode})
            }
        },
    )


@pytest.mark.usefixtures("log_hunt")
@pytest.mark.parametrize("fixture_name", ["doorbell_d225"])
@pytest.mark.parametrize(
    ("before", "after", "interval", "reason"),
    [
        (None, "W-ALWAYS-ON", UPDATE_INTERVAL, "it runs on its wiring"),
        ("WIRED_ALWAYS_ON", None, BATTERY_UPDATE_INTERVAL, "it runs on its battery"),
    ],
)
async def test_power_source_change_reloads_entry_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    before: str | None,
    after: str | None,
    interval: timedelta,
    reason: str,
) -> None:
    """Test a hybrid doorbell that changes between its battery and its wiring.

    Kept awake on its wiring, it streams and is read as often as a mains
    powered doorbell. A change of its power source reloads the entry once,
    which sets the doorbell up for its new source; the same source read
    again reloads nothing.
    """
    caplog.set_level(logging.INFO, logger=INTEGRATION_LOGGER)
    _hybrid(fake_device, before)
    await setup_integration(hass, mock_config_entry)
    runtime = mock_config_entry.runtime_data
    root = runtime.coordinators[runtime.device.info.device_id]
    assert runtime.device.info.streams is (before is not None)
    assert root.update_interval is not None

    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        wraps=hass.config_entries.async_schedule_reload,
    ) as reload:
        await advance(hass, freezer, root.update_interval)
        reload.assert_not_called()

        _set_power_mode(fake_device, after)
        await advance(hass, freezer, root.update_interval)
        await advance(hass, freezer, interval)

    reload.assert_called_once_with(ENTRY_ID)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    reloaded = mock_config_entry.runtime_data
    assert reloaded is not runtime
    assert reloaded.device.info.streams is (after is not None)
    assert reloaded.coordinators[reloaded.device.info.device_id].update_interval == (
        interval
    )
    assert _reload_logs(caplog) == [
        f"Reloading {mock_config_entry.title} because {reason}"
    ]


@pytest.mark.usefixtures("log_hunt")
@pytest.mark.parametrize("fixture_name", ["doorbell_d225"])
async def test_power_source_read_during_setup_never_reloads(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a hybrid doorbell that moves to its wiring between its connection and setup.

    The source the setup reads last is the one of the entry.
    """
    _hybrid(fake_device, None)
    on_battery = fake_device.responses["getDeviceInfo"]
    _set_power_mode(fake_device, "W-ALWAYS-ON")
    fake_device.set(
        "getDeviceInfo", [on_battery, fake_device.responses["getDeviceInfo"]]
    )
    mock_config_entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await hass.config_entries.async_setup(ENTRY_ID)
        await hass.async_block_till_done()
        await advance(hass, freezer)
        await advance(hass, freezer)

    reload.assert_not_called()
    assert mock_config_entry.runtime_data.device.info.battery_powered is False


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_paired_hybrid_doorbell_interval_follows_its_power(
    hass: HomeAssistant,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera paired with a hub that moves to its wiring and back.

    It is read as often as a mains powered camera while it runs on its
    wiring, and the entry is not reloaded for it.
    """
    camera = init_integration.runtime_data.coordinators[HUB_CAMERA_ID]
    child = fake_device.children[HUB_CAMERA_ID]
    assert camera.update_interval == BATTERY_UPDATE_INTERVAL

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        _set_power_mode(child, "W-ALWAYS-ON")
        await camera.async_refresh()
        assert camera.update_interval == UPDATE_INTERVAL

        _set_power_mode(child, None)
        await camera.async_refresh()

    assert camera.update_interval == BATTERY_UPDATE_INTERVAL
    reload.assert_not_called()


@pytest.mark.usefixtures("log_hunt")
async def test_reloaded_entry_reads_new_components(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a firmware that brings a component brings its entity with the reload.

    The camera announces no LED until it runs the new firmware, which the
    entry only learns by connecting again.
    """
    components = fake_device.responses["getAppComponentList"]
    names = components["app_component"]["app_component_list"]
    fake_device.set(
        "getAppComponentList",
        components
        | {
            "app_component": components["app_component"]
            | {"app_component_list": [item for item in names if item["name"] != "led"]}
        },
    )
    led = partial(
        entity_registry.async_get_entity_id,
        Platform.SWITCH,
        DOMAIN,
        f"{mock_config_entry.unique_id}_led",
    )
    await setup_integration(hass, mock_config_entry)
    assert led() is None

    fake_device.set("getAppComponentList", components)
    await advance(hass, freezer)
    assert led() is None

    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        wraps=hass.config_entries.async_schedule_reload,
    ) as reload:
        fake_device.set(*_running(fake_device, NEW_FIRMWARE))
        await advance(hass, freezer)
        await advance(hass, freezer)

    reload.assert_called_once_with(ENTRY_ID)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert (entity_id := led()) is not None
    assert hass.states.get(entity_id).state == STATE_ON


@pytest.mark.usefixtures("log_hunt")
async def test_firmware_read_during_setup_never_reloads(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a firmware that changes between the connection and the first refresh.

    The version the setup reads last is the one of the entry, and the
    version the registry kept from an earlier setup is never compared.
    """
    method, before = _running(
        fake_device, fake_device.identity[FIRMWARE_MEMBER[fake_device.dialect]]
    )
    fake_device.set(method, [before, _running(fake_device, NEW_FIRMWARE)[1]])
    mock_config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=ENTRY_ID,
        identifiers={_root(mock_config_entry)},
        sw_version="0.9.0 Build 200101 Rel.10101n",
    )

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await hass.config_entries.async_setup(ENTRY_ID)
        await hass.async_block_till_done()
        await advance(hass, freezer)
        await advance(hass, freezer)

    reload.assert_not_called()
    assert len(fake_device.requests(method)) > 2
    assert mock_config_entry.runtime_data.device.info.sw_version == NEW_FIRMWARE
    device_entry = device_registry.async_get_device_by_identifier(
        _root(mock_config_entry), ENTRY_ID
    )
    assert device_entry is not None
    assert device_entry.sw_version == NEW_FIRMWARE


@pytest.mark.usefixtures("log_hunt")
async def test_first_firmware_reported_taken_without_reload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a device that reports no firmware version at its connection.

    The first version it reports is taken as the one of the entry, a read
    without a version changes nothing, and a later change reloads the entry.
    """
    caplog.set_level(logging.INFO, logger=INTEGRATION_LOGGER)
    installed = fake_device.identity[FIRMWARE_MEMBER[fake_device.dialect]]
    fake_device.set(*_running(fake_device, None))
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.runtime_data.device.info.sw_version is None

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        for version in (None, installed, None):
            fake_device.set(*_running(fake_device, version))
            await advance(hass, freezer)
        reload.assert_not_called()

        fake_device.set(*_running(fake_device, NEW_FIRMWARE))
        await advance(hass, freezer)
        await advance(hass, freezer)

    reload.assert_called_once_with(ENTRY_ID)
    assert _reload_logs(caplog) == [
        f"Reloading {mock_config_entry.title} because its firmware changed from "
        f"{installed} to {NEW_FIRMWARE}"
    ]


@pytest.mark.usefixtures("init_integration")
async def test_firmware_change_while_unloading_reloads_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a new firmware read while the entry is unloaded.

    The next setup reads it, so nothing is reloaded; the entry still loaded
    after that read is reloaded at the next one.
    """
    runtime = mock_config_entry.runtime_data
    root = runtime.coordinators[runtime.device.info.device_id]
    fake_device.set(*_running(fake_device, NEW_FIRMWARE))

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
        await root.async_refresh()
        reload.assert_not_called()

        mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)
        await root.async_refresh()

    reload.assert_called_once_with(ENTRY_ID)


@pytest.mark.usefixtures("log_hunt")
@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_child_firmware_reloads_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test devices paired with a hub that run a new firmware.

    The hub reads their components again once it lists them with it, so
    the entry is not reloaded.
    """
    child = fake_device.children[HUB_CAMERA_ID]
    components = COMPONENT_LIST[fake_device.dialect]
    reads = len(fake_device.requests(components))
    child.set("getDeviceInfo", _renamed(child, "Garden camera", NEW_FIRMWARE))
    fake_device.relist(HUB_CAMERA_ID, sw_ver=NEW_FIRMWARE)
    fake_device.relist(HUB_SENSOR_ID, fw_ver=NEW_FIRMWARE)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)

    reload.assert_not_called()
    assert len(fake_device.requests(components)) > reads
    assert {
        device_registry.async_get_device_by_identifier(
            _linked(init_integration, device_id), ENTRY_ID
        ).sw_version
        for device_id in (HUB_CAMERA_ID, HUB_SENSOR_ID)
    } == {NEW_FIRMWARE}


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_child_with_the_mac_address_of_its_hub(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera the hub lists with the MAC address of the hub itself.

    The camera gets a device of its own, linked to the hub, which keeps the
    address.
    """
    _listed_with_the_hub_mac(fake_device)

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    hub_entry = device_registry.async_get_device_by_identifier(HUB_DEVICE, ENTRY_ID)
    camera_entry = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    assert hub_entry.connections == {(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:a2:00")}
    assert camera_entry.connections == set()
    assert camera_entry.via_device_id == hub_entry.id
    assert hass.states.get("switch.garden_camera_led").state == STATE_ON


async def test_registry_left_alone_while_identity_stays(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
) -> None:
    """Test that a refresh that brings the same identity writes nothing."""
    with patch.object(
        device_registry,
        "async_update_device",
        wraps=device_registry.async_update_device,
    ) as update:
        await advance(hass, freezer)

    update.assert_not_called()


async def test_identity_changed_before_registration(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a firmware that changed between the connection and the first read."""
    fake_device.set(
        "getDeviceInfo",
        [
            fake_device.responses["getDeviceInfo"],
            _renamed(fake_device, "Living room camera", "1.5.0"),
        ],
    )

    await setup_integration(hass, mock_config_entry)

    assert (
        device_registry.async_get_device_by_identifier(
            _root(mock_config_entry), ENTRY_ID
        ).sw_version
        == "1.5.0"
    )


async def _async_snapshot(
    entry: TapoKasaConfigEntry, coordinator: TapoKasaCoordinator
) -> bytes:
    """Return a still of the device of a coordinator, through its shared media."""
    media = await coordinator.async_media()
    return await media.session.async_snapshot(
        user_id=await media.recordings.async_user_id()
    )


async def test_media_shared_by_device(
    init_integration: TapoKasaConfigEntry, media_wire: MediaWire
) -> None:
    """Test that a device has one media service, which connects when first used."""
    runtime = init_integration.runtime_data
    (coordinator,) = runtime.coordinators.values()

    media = await coordinator.async_media()
    assert await coordinator.async_media() is media
    assert media.recordings.device is coordinator.device
    assert media.recordings.time_zone == ZoneInfo("Europe/Paris")
    assert not media_wire.dials

    assert await _async_snapshot(init_integration, coordinator) == JPEG
    assert await _async_snapshot(init_integration, coordinator) == JPEG
    assert [dial[:2] for dial in media_wire.dials] == [(HOST, MEDIA_PORT)]
    assert media_wire.last.lines[0] == "POST /stream HTTP/1.1"


async def test_media_day_search_names_the_session_client(
    init_integration: TapoKasaConfigEntry, fake_device: FakeDevice
) -> None:
    """Test that the day searches of a device name the client as its media session.

    A device that refuses its own identifiers is searched with the identity
    of the client, which is the one the media session of the device carries.
    """
    runtime = init_integration.runtime_data
    (coordinator,) = runtime.coordinators.values()
    refused = -71103
    fake_device.set(
        "searchVideoOfDay",
        [refused, refused, {"playback": {"search_video_results": []}}],
    )
    media = await coordinator.async_media()

    assert await media.recordings.async_recordings(date(2025, 12, 20)) == ()

    *_, search = fake_device.requests("searchVideoOfDay")
    assert search.params["playback"]["search_video_utility"] == {
        "channel": 0,
        "date": "20251220",
        "start_index": 0,
        "end_index": 999,
        "player_id": media.session.player.hex,
    }


async def test_media_concurrent_first_calls(
    init_integration: TapoKasaConfigEntry,
) -> None:
    """Test that calls made before any media service exists share one."""
    runtime = init_integration.runtime_data
    (coordinator,) = runtime.coordinators.values()

    first, second = await gather(
        coordinator.async_media(),
        coordinator.async_media(),
    )

    assert first is second


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_media_of_hub_child(
    init_integration: TapoKasaConfigEntry, media_wire: MediaWire
) -> None:
    """Test that a camera paired with a hub has its own media, through the hub."""
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]
    camera = runtime.coordinators[HUB_CAMERA_ID]

    hub_media = await hub.async_media()
    camera_media = await camera.async_media()
    assert camera_media is not hub_media
    assert camera_media.recordings.device is camera.device
    assert camera_media.recordings.time_zone == ZoneInfo("Europe/Paris")

    assert await _async_snapshot(init_integration, camera) == JPEG
    assert [dial[:2] for dial in media_wire.dials] == [(HOST, MEDIA_PORT)]
    assert media_wire.last.lines[0].startswith(
        f"POST /stream?deviceId={HUB_CAMERA_ID}&"
    )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("by_hand", [False, True])
async def test_media_of_hub_child_let_go(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
    media_wire: MediaWire,
    by_hand: bool,
) -> None:
    """Test that a camera of the hub let go closes its connection through the hub.

    The entry lets it go after enough complete lists without it, or as the
    user removes it once the latest complete list missed it. The coordinator
    let go gives no media service any more, the one of the hub stays as it
    is, and the camera listed again gets a new one.
    """
    runtime = init_integration.runtime_data
    coordinators = runtime.coordinators
    hub = coordinators[runtime.device.info.device_id]
    listing = fake_device.responses["getChildDeviceList"]
    hub_media = await hub.async_media()
    former = coordinators[HUB_CAMERA_ID]
    media = await former.async_media()
    assert await _async_snapshot(init_integration, former) == JPEG
    link = media_wire.last

    _relist(fake_device, _without(HUB_CAMERA_ID))
    for _ in range(1 if by_hand else CHILD_REMOVAL_LISTS):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    if by_hand:
        await media_wire.settle()
        assert not link.closed
        assert await async_remove_config_entry_device(
            hass,
            init_integration,
            device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID),
        )
    await media_wire.settle()

    assert HUB_CAMERA_ID not in coordinators
    assert link.closed
    with pytest.raises(TapoKasaConnectionError):
        await media.session.async_snapshot(user_id=1)
    with pytest.raises(HomeAssistantError) as raised:
        await former.async_media()
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "request_failed"
    assert MESSAGES["request_failed"]["message"]
    assert len(media_wire.dials) == 1
    assert await hub.async_media() is hub_media

    fake_device.set("getChildDeviceList", listing)
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    camera = coordinators[HUB_CAMERA_ID]
    assert await camera.async_media() is not media
    assert await _async_snapshot(init_integration, camera) == JPEG
    assert len(media_wire.dials) == 2


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_media_refused_to_a_call_overtaken_by_the_removal(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
) -> None:
    """Test a call for the media service of a camera the user removes meanwhile.

    The session of the camera was left when the turn of the call comes, which
    opens no other one: the camera the hub lists again gets a media service
    that reads the device its new coordinator refreshes.
    """
    coordinators = init_integration.runtime_data.coordinators
    former = coordinators[HUB_CAMERA_ID]
    await former.async_media()
    waiting, released = AsyncEvent(), AsyncEvent()

    async def async_wait(_name: str) -> None:
        """Hold the call until the test lets it go on."""
        waiting.set()
        await released.wait()

    with patch.object(dt_util, "async_get_time_zone", async_wait):
        call = hass.async_create_task(former.async_media())
        await waiting.wait()
        await former.async_forget()
        released.set()
        with pytest.raises(HomeAssistantError) as raised:
            await call
    assert raised.value.translation_key == "request_failed"

    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    camera = coordinators[HUB_CAMERA_ID]
    assert camera is not former
    assert (await camera.async_media()).recordings.device is camera.device


@pytest.mark.parametrize(
    "answer",
    [
        {"system": {"basic": {"timezone": "UTC+00:00", "zone_id": "Nowhere/Void"}}},
        {"system": {"basic": {"timezone": "UTC+00:00", "zone_id": 7}}},
        {"system": {"basic": {"timezone": "UTC+00:00"}}},
    ],
)
async def test_media_time_zone_follows_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
    answer: Any,
) -> None:
    """Test the time zone of the recordings, from the latest read of the device.

    A device that tells no time zone known here is taken to be in the time
    zone of Home Assistant.
    """
    runtime = init_integration.runtime_data
    (coordinator,) = runtime.coordinators.values()
    media = await coordinator.async_media()

    fake_device.set("getTimezone", answer)
    await advance(hass, freezer)
    assert await coordinator.async_media() is media
    assert media.recordings.time_zone is dt_util.get_default_time_zone()
    assert media.recordings.time_zone != ZoneInfo("Europe/Paris")

    fake_device.set(
        "getTimezone",
        {"system": {"basic": {"timezone": "UTC-05:00", "zone_id": "America/Toronto"}}},
    )
    await advance(hass, freezer)
    await coordinator.async_media()
    assert media.recordings.time_zone == ZoneInfo("America/Toronto")


async def test_media_time_zone_while_refused(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the time zone of the recordings while the device refuses to tell it.

    The zone last read stays until the read is given up, then the time zone
    of Home Assistant stands in.
    """
    runtime = init_integration.runtime_data
    (coordinator,) = runtime.coordinators.values()
    media = await coordinator.async_media()

    fake_device.set("getTimezone", REFUSED)
    await advance(hass, freezer)
    await coordinator.async_media()
    assert media.recordings.time_zone == ZoneInfo("Europe/Paris")

    await give_up(hass, freezer, runtime.device, catalog.TIMEZONE)
    await coordinator.async_media()
    assert media.recordings.time_zone is dt_util.get_default_time_zone()


async def test_media_closed_at_unload(
    hass: HomeAssistant, init_integration: TapoKasaConfigEntry, media_wire: MediaWire
) -> None:
    """Test that unloading the entry closes the media connections for good."""
    runtime = init_integration.runtime_data
    (coordinator,) = runtime.coordinators.values()
    media = await coordinator.async_media()
    assert await _async_snapshot(init_integration, coordinator) == JPEG

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await media_wire.settle()

    assert media_wire.last.closed
    with pytest.raises(TapoKasaConnectionError):
        await media.session.async_snapshot(user_id=1)
    assert len(media_wire.dials) == 1
    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_media()
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "media_closed"
    assert MESSAGES["media_closed"]["message"]


async def test_media_refused_after_unload_without_use(
    hass: HomeAssistant, init_integration: TapoKasaConfigEntry
) -> None:
    """Test that a media service requested after the unload is never created.

    The entry used no media service before it unloaded.
    """
    runtime = init_integration.runtime_data
    (coordinator,) = runtime.coordinators.values()

    assert await hass.config_entries.async_unload(init_integration.entry_id)

    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_media()
    assert raised.value.translation_key == "media_closed"


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_sub_ghz_device_follows_hub(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a sub-GHz device publishes what its hub lists, at each hub refresh.

    Its own refresh, which wakes the device, does not run for that; its
    listeners only hear of a change, and its registry entry takes the new
    name and firmware, while a name the user gave stays. A registry device
    removed behind the back of the entry, while the hub lists the device,
    comes back at the next hub refresh as Home Assistant restores it.
    """
    climate = init_integration.runtime_data.coordinators[CLIMATE_ID]
    published: list[float] = []
    unsubscribe = climate.async_add_listener(
        lambda: published.append(climate.data.get(catalog.CHILD_ENTRY, "current_temp"))
    )
    device_entry = climate.async_device_entry()
    device_registry.async_update_device(device_entry.id, name_by_user="Pantry")

    with patch.object(
        climate.device, "async_refresh", wraps=climate.device.async_refresh
    ) as refresh:
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        assert not published
        fake_device._relist(
            CLIMATE_ID,
            lambda entry: (
                entry
                | {
                    "nickname": _encoded("Wine cellar climate"),
                    "fw_ver": "1.6.0 Build 250101 Rel.100000",
                    "current_temp": 12.5,
                }
            ),
        )
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        refresh.assert_not_awaited()

    assert published == [12.5]
    device_entry = device_registry.async_get(device_entry.id)
    assert (device_entry.name, device_entry.name_by_user, device_entry.sw_version) == (
        "Wine cellar climate",
        "Pantry",
        "1.6.0 Build 250101 Rel.100000",
    )

    device_registry.async_remove_device(device_entry.id)
    fake_device._relist(
        CLIMATE_ID, lambda entry: entry | {"nickname": _encoded("Attic climate")}
    )
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert climate.device.info.name == "Attic climate"
    restored = climate.async_device_entry()
    assert restored is not None
    assert (restored.id, restored.name, restored.name_by_user) == (
        device_entry.id,
        "Attic climate",
        "Pantry",
    )
    unsubscribe()


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_child_out_of_reach_logged_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a device the hub lists out of reach and within reach in turn.

    Each change is logged once, however many refreshes of the hub list the
    device the same way, and every later change is logged again.
    """
    caplog.set_level(logging.INFO, logger=INTEGRATION_LOGGER)
    climate = init_integration.runtime_data.coordinators[CLIMATE_ID]

    for _ in range(2):
        for reach, online in ((fake_device.offline, False), (fake_device.online, True)):
            reach(CLIMATE_ID)
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)
            assert climate.online is online

    assert (
        _coordinator_logs(caplog, logging.INFO)
        == [
            "Kitchen climate is out of reach of Kitchen hub",
            "Kitchen climate is within reach of Kitchen hub again",
        ]
        * 2
    )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_write_to_device_hub_no_longer_lists(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a write to a paired camera the latest complete list of its hub misses.

    The write is refused without any request, as a device no longer paired
    rather than out of reach, while any other failure keeps its own
    translation. The device reached directly is never missed.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]
    child = runtime.coordinators[HUB_CAMERA_ID]
    _relist(fake_device, _without(HUB_CAMERA_ID))
    await advance(hass, freezer)

    with pytest.raises(HomeAssistantError) as raised:
        await async_execute(child, child.device.async_call("setLedStatus"))

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "child_removed"
    assert not fake_device.children[HUB_CAMERA_ID].requests("setLedStatus")
    refused = TapoKasaDeviceError(code=REFUSED, method="setLedStatus")
    assert child.failure_translation(refused) == error_translation(refused)
    assert child.unlisted
    assert not hub.unlisted


def test_trigger_callback_declared_once() -> None:
    """Test that the trigger log poller and its protocol share one callback type."""
    assert {
        get_annotations(register)["listener"]
        for register in (TapoKasaTriggerPoller.register, TapoKasaHubEvents.register)
    } == {TapoKasaTriggerCallback}


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_children_follow_hub_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that the paired devices are out of reach while their hub fails.

    A single failure of the hub keeps them, the next one in a row does not,
    and the recovery of the hub brings them back.
    """
    coordinators = init_integration.runtime_data.coordinators
    hub, climate, motion = coordinators.values()
    notified: list[bool] = []
    climate.async_add_listener(lambda: notified.append(climate.online))
    identity = fake_device.responses["get_device_info"]
    fake_device.set("get_device_info", [SMART_REFUSED, SMART_REFUSED, identity])

    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert hub.last_update_success
    assert climate.online
    assert not notified

    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert not hub.last_update_success
    assert not climate.online
    assert not motion.online
    assert notified == [False]

    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert hub.last_update_success
    assert climate.online
    assert motion.online
    assert notified == [False, True]


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_device_paired_then_unpaired_while_running(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a device the hub pairs, then forgets, while the entry runs.

    The paired device gets its coordinator and its registry entry, linked to
    the hub and without network address, and the platforms are told. Its
    first read runs as a task named after its name, since Home Assistant
    logs the names of the tasks that do not end in time, never after its
    identifier. The device the hub forgets leaves after enough complete
    lists without it, even when the user already removed it by hand.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]
    signals: list[None] = []
    async_dispatcher_connect(
        hass,
        SIGNAL_NEW_DEVICE.format(ENTRY_ID),
        callback(lambda: signals.append(None)),
    )
    motion = next(
        entry
        for entry in listed_entries(fake_device.responses, fake_device.dialect)
        if entry["device_id"] == MOTION_ID
    )
    _relist(
        fake_device,
        lambda entries: [
            *entries,
            motion
            | {
                "device_id": PAIRED_ID,
                "nickname": _encoded("Porch motion"),
                "mac": "020000001002",
            },
        ],
    )
    fake_device._edit(
        COMPONENT_LIST[fake_device.dialect],
        COMPONENT_LIST_KEY,
        lambda entries: [
            *entries,
            next(entry for entry in entries if entry["device_id"] == MOTION_ID)
            | {"device_id": PAIRED_ID},
        ],
    )

    with patch.object(
        ConfigEntry,
        "async_create_background_task",
        autospec=True,
        side_effect=ConfigEntry.async_create_background_task,
    ) as create_task:
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    names = [
        call.kwargs["name"] if "name" in call.kwargs else call.args[3]
        for call in create_task.call_args_list
    ]
    assert f"{DOMAIN} first refresh of Porch motion" in names
    assert not [name for name in names if PAIRED_ID in name]
    paired = runtime.coordinators[PAIRED_ID]
    assert (paired.name, paired.hub, paired.update_interval) == (
        "Porch motion",
        hub,
        BATTERY_UPDATE_INTERVAL,
    )
    assert signals == [None]
    device_entry = paired.async_device_entry()
    assert device_entry.name == "Porch motion"
    assert not device_entry.connections
    assert device_entry.via_device_id == hub.async_device_entry().id
    assert not fake_device.relays()

    _relist(fake_device, _without(PAIRED_ID))
    for _ in range(CHILD_REMOVAL_LISTS - 1):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert not paired.online
    device_registry.async_remove_device(device_entry.id)
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert PAIRED_ID not in runtime.coordinators
    assert signals == [None, None]
    assert [*runtime.coordinators] == [hub.device.info.device_id, CLIMATE_ID, MOTION_ID]


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_new_devices_registered_at_a_bounded_pace(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a hub listing ever new devices cannot grow the registry without bound.

    Home Assistant keeps a record of every device it removes. The setup
    registers the hub and the two devices it pairs, which leaves room for
    one more device within the window: a hub that keeps replacing its
    devices by new ones gets one of them registered whatever the rounds, and
    the others wait, which a warning tells once. A reload starts no count
    over, and the devices already registered need no room. The waiting
    devices are registered once the earlier ones left the window, which is
    logged.
    """
    caplog.set_level(logging.INFO, logger=INTEGRATION_LOGGER)
    events = async_capture_events(hass, dr.EVENT_DEVICE_REGISTRY_UPDATED)
    rounds = [
        [f"{turn:02X}{index:038X}" for index in range(COPIES)] for turn in range(ROUNDS)
    ]

    with patch(ROOM_CONSTANT, ROOM):
        await setup_integration(hass, mock_config_entry)
        assert _created(events) == 1 + 2
        for device_ids in rounds:
            _copies(fake_device, *device_ids)
            for _ in range(CHILD_REMOVAL_LISTS):
                await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        coordinators = mock_config_entry.runtime_data.coordinators
        assert [*coordinators][1:] == [CLIMATE_ID, MOTION_ID]
        assert _created(events) == 1 + ROOM
        waits = [
            message
            for message in _coordinator_logs(caplog, logging.WARNING)
            if message.startswith("Devices")
        ]
        assert waits == [
            f"Devices {mock_config_entry.title} lists wait to be added, since at "
            f"most {ROOM} devices new to Home Assistant are added within 24 hours: "
            "they are added as earlier ones get older"
        ]

        await hass.config_entries.async_reload(ENTRY_ID)
        await hass.async_block_till_done()
        coordinators = mock_config_entry.runtime_data.coordinators
        assert [*coordinators][1:] == [CLIMATE_ID, MOTION_ID]
        assert _created(events) == 1 + ROOM

        await advance(hass, freezer, CHILD_ADOPTION_WINDOW)

    assert [*coordinators][1:] == [CLIMATE_ID, MOTION_ID, *rounds[-1]]
    assert _created(events) == 1 + ROOM + COPIES
    assert (
        f"No device {mock_config_entry.title} lists waits to be added any more"
        in _coordinator_logs(caplog, logging.INFO)
    )


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_removed_entry_forgets_its_registrations(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    encryption: TapoKasaEncryption,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that an entry added again after its removal gets its devices at once.

    The removal of the entry removes its devices from the registry, to which
    they are new again: the registrations of the removed entry no longer
    count, so that they do not leave the devices waiting.
    """
    with patch(ROOM_CONSTANT, 2):
        await setup_integration(hass, mock_config_entry)
        await hass.config_entries.async_remove(ENTRY_ID)
        await hass.async_block_till_done()
        await setup_integration(hass, entry := config_entry_of(fake_device, encryption))

    assert [*entry.runtime_data.coordinators][1:] == [CLIMATE_ID, MOTION_ID]
    assert not _coordinator_logs(caplog, logging.WARNING)


@pytest.mark.parametrize("fixture_name", ["hub_h100_paged"])
async def test_registry_pruned_from_complete_list(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a child list cut short removes no device from the registry.

    The devices the entry no longer stands for leave once as many lists
    read in full as the client waits for before it removes a child said so.
    """
    mock_config_entry.add_to_hass(hass)
    former = _former(hass, mock_config_entry)
    fake_device.shifted.add(CHILD_LIST[fake_device.dialect])

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    coordinators = mock_config_entry.runtime_data.coordinators
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert len(coordinators) == 1
    assert device_registry.async_get(former.id) is not None

    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert device_registry.async_get(former.id) is not None

    fake_device.shifted.clear()
    for _ in range(CHILD_REMOVAL_LISTS - 1):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        assert device_registry.async_get(former.id) is not None
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert device_registry.async_get(former.id) is None
    assert len(coordinators) == 1 + len(
        [*listed_entries(fake_device.responses, fake_device.dialect)]
    )


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_cameras_listed_apart_registered(
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
) -> None:
    """Test that each camera a hub lists apart is a device of the entry, linked to the hub.

    It is registered under the entry with its MAC address, which keys it,
    and its link to the hub, with its alias and its model. Its entities are
    disabled, with unique ids made of its key and the setting they show.
    """
    hub_entry = device_registry.async_get_device_by_identifier(
        _root(init_integration), ENTRY_ID
    )
    coordinators = init_integration.runtime_data.coordinators
    hub_id = init_integration.runtime_data.device.info.device_id

    assert [*coordinators] == [hub_id, GARDEN_APART, PORCH_APART]
    for device_id, mac, name in (
        (GARDEN_APART, "02:00:00:00:c2:60", "Garden camera"),
        (PORCH_APART, "02:00:00:00:c2:61", "Porch camera"),
    ):
        assert coordinators[device_id].hub is coordinators[hub_id]
        device_entry = device_registry.async_get_device_by_identifier(
            (DOMAIN, mac), ENTRY_ID
        )
        assert _linked(init_integration, device_id) in device_entry.identifiers
        assert device_entry.via_device_id == hub_entry.id
        assert device_entry.connections == {(dr.CONNECTION_NETWORK_MAC, mac)}
        assert (
            device_entry.name,
            device_entry.model,
            device_entry.hw_version,
            device_entry.sw_version,
        ) == (name, "C260", None, None)
        assert {
            entity.unique_id: entity.disabled_by
            for entity in er.async_entries_for_device(
                entity_registry, device_entry.id, include_disabled_entities=True
            )
        } == {
            f"{mac}_{key}": er.RegistryEntryDisabler.INTEGRATION
            for key in APART_SETTINGS
        }


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
async def test_camera_listed_apart_with_the_mac_address_of_its_hub(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera listed apart with the MAC address of the hub itself.

    The camera gets a device of its own, linked to the hub, which keeps the
    address.
    """
    _listed_apart_with_the_hub_mac(fake_device)

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    hub_entry = device_registry.async_get_device_by_identifier(
        _root(mock_config_entry), ENTRY_ID
    )
    camera_entry = device_registry.async_get_device_by_identifier(
        _linked(mock_config_entry, GARDEN_APART), ENTRY_ID
    )
    assert hub_entry.connections == {(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:a5:02")}
    assert camera_entry.connections == set()
    assert camera_entry.via_device_id == hub_entry.id


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_camera_listed_apart_removed_then_listed_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test cameras a hub stops listing apart, lists again and lists anew, without a reload.

    A camera missing from the list goes out of reach at the first list
    without it and leaves the entry with its entities after enough lists in
    a row, its registry device kept without the hub. Listed again, it comes
    back on that device with the same unique ids, and a camera listed for
    the first time with the MAC address of another one is keyed by its link
    to the hub.
    """
    caplog.set_level(logging.INFO, logger=INTEGRATION_LOGGER)
    coordinators = init_integration.runtime_data.coordinators
    garden = _linked(init_integration, GARDEN_APART)
    unique_ids = {
        entity.unique_id
        for entity in er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
    }
    listing = [*general_entries(fake_device.responses)]
    signals: list[None] = []
    async_dispatcher_connect(
        hass,
        SIGNAL_NEW_DEVICE.format(ENTRY_ID),
        callback(lambda: signals.append(None)),
    )
    _relist_apart(fake_device, _without(GARDEN_APART))

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        for _ in range(CHILD_REMOVAL_LISTS - 1):
            await advance(hass, freezer)
            assert not coordinators[GARDEN_APART].online
            assert coordinators[GARDEN_APART].unlisted
            assert coordinators[PORCH_APART].online
            assert not coordinators[PORCH_APART].unlisted
        await advance(hass, freezer)

        assert GARDEN_APART not in coordinators
        kept = device_registry.async_get_device_by_identifier(garden, ENTRY_ID)
        assert kept is not None
        assert kept.via_device_id is None
        assert signals == [None]
        assert (
            "Letting Garden camera go, which Hallway base no longer lists"
            in _coordinator_logs(caplog, logging.INFO)
        )

        _relist_apart(
            fake_device,
            lambda _: [
                *listing,
                listing[0] | {"device_id": SHED_APART, "alias": "Shed"},
            ],
        )
        await advance(hass, freezer)

    reload.assert_not_called()
    assert [*coordinators][1:] == [PORCH_APART, GARDEN_APART, SHED_APART]
    assert coordinators[GARDEN_APART].online
    assert not coordinators[GARDEN_APART].unlisted
    hub_entry = device_registry.async_get_device_by_identifier(
        _root(init_integration), ENTRY_ID
    )
    for device_id in (GARDEN_APART, SHED_APART):
        device_entry = device_registry.async_get_device_by_identifier(
            _linked(init_integration, device_id), ENTRY_ID
        )
        assert device_entry.via_device_id == hub_entry.id
    assert device_registry.async_get(kept.id).via_device_id == hub_entry.id
    shed = _linked(init_integration, SHED_APART)
    assert coordinators[SHED_APART].identifier == shed[1]
    assert device_registry.async_get_device_by_identifier(shed, ENTRY_ID).name == "Shed"
    assert {
        entity.unique_id
        for entity in er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
    } == unique_ids | {f"{shed[1]}_{key}" for key in APART_SETTINGS}
    assert signals == [None, None]


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
async def test_camera_listed_apart_removed_by_hand(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that the user removes a camera listed apart only once its list misses it.

    It comes back with a new coordinator once the hub lists it again.
    """
    coordinators = init_integration.runtime_data.coordinators
    garden = device_registry.async_get_device_by_identifier(
        _linked(init_integration, GARDEN_APART), ENTRY_ID
    )
    listing = [*general_entries(fake_device.responses)]
    refusal = await _async_refused_removal(hass, init_integration, garden)
    assert refusal.translation_key == "remove_listed_camera"
    assert refusal.translation_placeholders == {
        "device": garden.name,
        "hub": "Hallway base",
    }

    _relist_apart(fake_device, _without(GARDEN_APART))
    await advance(hass, freezer)
    assert await async_remove_config_entry_device(hass, init_integration, garden)
    assert GARDEN_APART not in coordinators

    _relist_apart(fake_device, lambda _: listing)
    await advance(hass, freezer)
    assert coordinators[GARDEN_APART].online


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
async def test_cameras_listed_apart_no_more_in_an_answer_that_omits_the_list(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a hub that lists no camera apart any more and leaves the list out.

    Its section of these cameras without the list is an empty list read in
    full: the user removes a camera once the hub answers it, and the other
    one leaves the entry after enough of them in a row, its registry device
    kept without the hub.
    """
    coordinators = init_integration.runtime_data.coordinators
    garden = device_registry.async_get_device_by_identifier(
        _linked(init_integration, GARDEN_APART), ENTRY_ID
    )
    porch = _linked(init_integration, PORCH_APART)
    fake_device.set(catalog.GENERAL_CAMERAS.method, general_without_list())

    await advance(hass, freezer)
    assert not coordinators[PORCH_APART].online
    assert coordinators[PORCH_APART].unlisted
    assert await async_remove_config_entry_device(hass, init_integration, garden)
    assert GARDEN_APART not in coordinators

    for _ in range(CHILD_REMOVAL_LISTS - 2):
        await advance(hass, freezer)
        assert PORCH_APART in coordinators
    await advance(hass, freezer)

    assert PORCH_APART not in coordinators
    kept = device_registry.async_get_device_by_identifier(porch, ENTRY_ID)
    assert kept is not None
    assert kept.via_device_id is None


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_camera_listed_apart_on_a_hub_refusing_the_list(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera listed apart whose hub starts refusing the list of such cameras.

    The hub is asked again at each refresh once the hold of the refusal
    before has passed, and the camera stays a device of the entry, with
    its entities available and showing what the latest list said, however
    many refusals come. The hub no longer tells whether it holds the
    camera, so the user may remove it, and it comes back once the hub
    answers the list again, without a reload.
    """
    coordinators = init_integration.runtime_data.coordinators
    camera = coordinators[GARDEN_APART]
    garden = device_registry.async_get_device_by_identifier(
        _linked(init_integration, GARDEN_APART), ENTRY_ID
    )
    shown = {
        entity_id: state_of(hass, entity_id)
        for entity_id in hass.states.async_entity_ids(Platform.BINARY_SENSOR)
        if entity_id.startswith("binary_sensor.garden_camera")
    }
    assert shown
    listing = fake_device.responses[catalog.GENERAL_CAMERAS.method]
    fake_device.set(catalog.GENERAL_CAMERAS.method, NO_SUCH_METHOD)
    asked = len(fake_device.requests(catalog.GENERAL_CAMERAS.method))

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        for refusal in range(1, CHILD_REMOVAL_LISTS + 2):
            await advance(hass, freezer, timedelta(hours=1))
            assert len(fake_device.requests(catalog.GENERAL_CAMERAS.method)) == (
                asked + refusal
            )
            assert coordinators[GARDEN_APART] is camera
            assert camera.online
            assert not camera.unlisted
            assert {entity_id: state_of(hass, entity_id) for entity_id in shown} == (
                shown
            )

        assert await async_remove_config_entry_device(hass, init_integration, garden)
        await advance(hass, freezer, timedelta(hours=1))
        assert GARDEN_APART not in coordinators

        fake_device.set(catalog.GENERAL_CAMERAS.method, listing)
        await advance(hass, freezer, timedelta(hours=1))

    reload.assert_not_called()
    assert coordinators[GARDEN_APART] is not camera
    assert coordinators[GARDEN_APART].online
    assert {entity_id: state_of(hass, entity_id) for entity_id in shown} == shown


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("code", sorted(REQUEST_REFUSALS))
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "log_hunt")
async def test_cameras_listed_apart_refused_at_the_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    code: int,
) -> None:
    """Test a hub that refuses the list of the cameras it lists apart at the setup.

    The hub does not know the request, and so does not have the list: the
    entry is set up with the hub alone, which is not asked for the list
    again however long the entry runs, and the refusal is logged once, at
    debug level, with no warning. A reload asks again, and the cameras the
    hub lists then get their coordinators, registry devices linked to the
    hub and entities.
    """
    caplog.set_level(logging.DEBUG, logger=INTEGRATION_LOGGER)
    method = catalog.GENERAL_CAMERAS.method
    listing = fake_device.responses[method]
    fake_device.set(method, code)
    await setup_integration(hass, mock_config_entry)
    coordinators = mock_config_entry.runtime_data.coordinators
    hub_id = mock_config_entry.runtime_data.device.info.device_id

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert [*coordinators] == [hub_id]
    assert mock_config_entry.runtime_data.device.general_refused
    assert (
        catalog.GENERAL_CAMERAS.key not in mock_config_entry.runtime_data.device.backoff
    )
    assert not hass.states.async_entity_ids(Platform.BINARY_SENSOR)

    fake_device.set(method, listing)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        for _ in range(HOURLY_REFRESHES):
            await advance(hass, freezer, timedelta(hours=1))

    reload.assert_not_called()
    assert len(fake_device.requests(method)) == 1
    assert [*coordinators] == [hub_id]
    assert apart_refusals(caplog) == [logging.DEBUG]

    await hass.config_entries.async_reload(ENTRY_ID)
    await hass.async_block_till_done()

    assert not mock_config_entry.runtime_data.device.general_refused
    assert [*mock_config_entry.runtime_data.coordinators] == [
        hub_id,
        GARDEN_APART,
        PORCH_APART,
    ]
    hub_entry = device_registry.async_get_device_by_identifier(
        _root(mock_config_entry), ENTRY_ID
    )
    for device_id in (GARDEN_APART, PORCH_APART):
        device_entry = device_registry.async_get_device_by_identifier(
            _linked(mock_config_entry, device_id), ENTRY_ID
        )
        assert device_entry.via_device_id == hub_entry.id
        assert {
            entity.unique_id
            for entity in er.async_entries_for_device(
                entity_registry, device_entry.id, include_disabled_entities=True
            )
        } == {
            f"{identifier_of(GENERAL_HUB, device_id)[0]}_{key}"
            for key in APART_SETTINGS
        }
    assert hass.states.async_entity_ids(Platform.BINARY_SENSOR)


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "log_hunt")
async def test_new_firmware_asks_again_for_the_cameras_listed_apart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a hub whose firmware stops and starts having the list of the cameras apart.

    A refusal of the list as a request the hub does not know, from a hub
    that answered it since the connection, is held: the hub is asked again
    once the hold passed. A new firmware reloads the entry, and a hub that
    refuses the list at the connection then does not have it: the cameras
    it listed keep their registry devices, with their entities unavailable,
    and none gets a coordinator however long the entry runs. A firmware
    that has the list again reloads the entry once more, and they are back
    with the same registry devices.
    """
    method = catalog.GENERAL_CAMERAS.method
    listing = fake_device.responses[method]
    devices = {
        device_id: device_registry.async_get_device_by_identifier(
            _linked(init_integration, device_id), ENTRY_ID
        ).id
        for device_id in (GARDEN_APART, PORCH_APART)
    }
    shown = {
        entity.entity_id
        for device_id in devices.values()
        for entity in er.async_entries_for_device(entity_registry, device_id)
        if entity.domain == Platform.BINARY_SENSOR
    }
    assert shown
    hub_id = fake_device.device_id
    fake_device.set(method, NO_SUCH_METHOD)
    asked = len(fake_device.requests(method))

    for refusal in (1, 2):
        await advance(hass, freezer, timedelta(hours=1))
        assert len(fake_device.requests(method)) == asked + refusal
        assert (
            catalog.GENERAL_CAMERAS.key in init_integration.runtime_data.device.backoff
        )
        assert not init_integration.runtime_data.device.general_refused
        assert [*init_integration.runtime_data.coordinators] == [hub_id, *devices]

    fake_device.set(*_running(fake_device, NEW_FIRMWARE))
    await advance(hass, freezer, timedelta(hours=1))
    await hass.async_block_till_done()
    asked = len(fake_device.requests(method))
    for _ in range(HOURLY_REFRESHES):
        await advance(hass, freezer, timedelta(hours=1))

    assert init_integration.runtime_data.device.info.sw_version == NEW_FIRMWARE
    assert init_integration.runtime_data.device.general_refused
    assert len(fake_device.requests(method)) == asked
    assert [*init_integration.runtime_data.coordinators] == [hub_id]
    assert all(device_registry.async_get(device_id) for device_id in devices.values())
    assert {entity_id: state_of(hass, entity_id) for entity_id in shown} == (
        dict.fromkeys(shown, STATE_UNAVAILABLE)
    )

    fake_device.set(method, listing)
    fake_device.set(*_running(fake_device, OTHER_FIRMWARE))
    await advance(hass, freezer, timedelta(hours=1))
    await hass.async_block_till_done()

    assert init_integration.runtime_data.device.info.sw_version == OTHER_FIRMWARE
    assert not init_integration.runtime_data.device.general_refused
    assert {
        device_id: coordinator.async_device_entry().id
        for device_id, coordinator in init_integration.runtime_data.coordinators.items()
        if device_id != hub_id
    } == devices
    assert STATE_UNAVAILABLE not in {state_of(hass, entity_id) for entity_id in shown}


@pytest.mark.parametrize("fixture_name", ["hub_h200_empty"])
async def test_registry_pruned_while_the_hub_refuses_the_cameras_listed_apart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the registry of a hub that refuses the list of the cameras it lists apart.

    Some firmware does not know that list, which the hub refuses for good
    at the connection, so that the complete child lists count without it:
    the devices the entry no longer stands for leave once as many of them
    as for a child list alone said so, the first one at the setup. The
    cameras the record names as listed apart stay, out of reach, and one
    the list holds once a reload reads it keeps its registry device.
    """
    camera = next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
    _list_apart(fake_device, camera)
    listing = fake_device.responses[catalog.GENERAL_CAMERAS.method]
    fake_device.set(catalog.GENERAL_CAMERAS.method, NO_SUCH_METHOD)
    mock_config_entry.add_to_hass(hass)
    former = _former(hass, mock_config_entry)
    garden = _former(hass, mock_config_entry, GARDEN_APART, GARDEN_KEY)
    hass_storage[RECORD] = _stored({GARDEN_APART: (GARDEN_KEY, True)})

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    coordinators = mock_config_entry.runtime_data.coordinators
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.device.general_refused
    assert GARDEN_APART not in coordinators
    for _ in range(CHILD_REMOVAL_LISTS - 2):
        await advance(hass, freezer)
        assert device_registry.async_get(former.id) is not None
    await advance(hass, freezer)

    assert device_registry.async_get(former.id) is None
    assert device_registry.async_get(garden.id) is not None
    await advance(hass, freezer, REGISTRIES_STORED)
    assert hass_storage[RECORD] == _stored({GARDEN_APART: (GARDEN_KEY, True)})
    for _ in range(CHILD_REMOVAL_LISTS):
        await advance(hass, freezer)
    assert device_registry.async_get(garden.id) is not None

    fake_device.set(catalog.GENERAL_CAMERAS.method, listing)
    await hass.config_entries.async_reload(ENTRY_ID)
    await hass.async_block_till_done()

    assert (
        mock_config_entry.runtime_data.coordinators[GARDEN_APART]
        .async_device_entry()
        .id
        == garden.id
    )


@pytest.mark.parametrize("fixture_name", ["hub_h200_empty"])
async def test_recorded_camera_listed_apart_outlasts_the_child_lists(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a recorded camera listed apart whose list the hub answers only late.

    The hub refuses the list of the cameras it lists apart, with a code
    that tells no request it does not know, at the setup and at the
    refresh after it, so that the complete child lists count without it,
    then answers it in full without the camera the record names at the
    refresh that ends their count. The devices the entry no longer stands
    for leave then, while the recorded camera keeps its registry device,
    linked to the hub, until as many complete lists of these cameras as for
    a child list missed it: it then keeps it without the hub, and its place
    in the record for when the hub lists it again.
    """
    method = catalog.GENERAL_CAMERAS.method
    _list_apart(
        fake_device, next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
    )
    fake_device.set(method, UNKNOWN_CODE)
    mock_config_entry.add_to_hass(hass)
    former = _former(hass, mock_config_entry)
    garden = _former(hass, mock_config_entry, GARDEN_APART, GARDEN_KEY)
    hass_storage[RECORD] = _stored({GARDEN_APART: (GARDEN_KEY, True)})

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    asked = len(fake_device.requests(method))
    await advance(hass, freezer)
    assert len(fake_device.requests(method)) == asked + 1
    assert not mock_config_entry.runtime_data.device.general_refused
    assert device_registry.async_get(former.id) is not None

    fake_device.set(method, catalog.nest(*catalog.GENERAL_LIST_PATH, value=[]))
    await advance(hass, freezer, timedelta(hours=1))

    assert len(fake_device.requests(method)) == asked + 2
    assert (state := mock_config_entry.runtime_data.device.general_state) is not None
    assert state.complete
    assert device_registry.async_get(former.id) is None
    for _ in range(CHILD_REMOVAL_LISTS - 1):
        assert device_registry.async_get(garden.id).via_device_id is not None
        await advance(hass, freezer)
    assert device_registry.async_get(garden.id).via_device_id is None
    await advance(hass, freezer, REGISTRIES_STORED)
    assert hass_storage[RECORD] == _stored({GARDEN_APART: (GARDEN_KEY, True)})


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_leaving_the_child_list_for_the_cameras_listed_apart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera of the child list that the hub then lists apart from it alone.

    The child list it leaves misses it, whatever the other list holds: the
    camera goes out of reach and the user may remove it by hand, after
    which it does not come back as the device relayed to. The refresh in
    which the client lets it go, once enough child lists missed it, reads
    the list of the cameras listed apart after the child list, and so adds
    it at once as a camera listed so.
    """
    listed = next(
        entry
        for entry in listed_entries(fake_device.responses, fake_device.dialect)
        if entry["device_id"] == HUB_CAMERA_ID
    )
    _list_apart(
        fake_device,
        next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
        | {key: listed[key] for key in ("device_id", "mac", "alias")},
    )
    await setup_integration(hass, mock_config_entry)
    coordinators = mock_config_entry.runtime_data.coordinators
    camera = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    assert camera is not None
    assert not coordinators[HUB_CAMERA_ID].device.general

    _relist(fake_device, _without(HUB_CAMERA_ID))
    await advance(hass, freezer)

    assert coordinators[HUB_CAMERA_ID].unlisted
    assert not coordinators[HUB_CAMERA_ID].online
    assert await async_remove_config_entry_device(hass, mock_config_entry, camera)
    for _ in range(CHILD_REMOVAL_LISTS - 2):
        assert HUB_CAMERA_ID not in coordinators
        await advance(hass, freezer)
    assert HUB_CAMERA_ID not in coordinators

    await advance(hass, freezer)

    assert coordinators[HUB_CAMERA_ID].device.general
    assert coordinators[HUB_CAMERA_ID].online
    assert not coordinators[HUB_CAMERA_ID].unlisted


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
async def test_camera_listed_apart_follows_its_hub(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a camera listed apart shows what the latest list of its hub says.

    A new alias shows on its device page at the next refresh of the hub,
    and the camera is never asked anything itself.
    """
    coordinators = init_integration.runtime_data.coordinators
    _relist_apart(
        fake_device,
        lambda entries: [
            entries[0] | {"alias": "Garden gate", "plan_24h_record": True},
            *entries[1:],
        ],
    )

    await advance(hass, freezer)

    camera = coordinators[GARDEN_APART]
    assert camera.data.get(catalog.GENERAL_ENTRY, "plan_24h_record") is True
    assert (
        device_registry.async_get_device_by_identifier(
            _linked(init_integration, GARDEN_APART), ENTRY_ID
        ).name
        == "Garden gate"
    )

    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)

    assert camera.last_update_success
    assert fake_device.relays() == []


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.SWITCH]])
async def test_camera_listed_apart_adopted_by_the_child_list(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera a hub lists apart that its child list then adopts, without a reload.

    The refresh of the hub that replaces the device takes its coordinator
    away, with a line in the log, leaves its registry device as it is, and
    gives the device relayed another coordinator on that registry device,
    under the same key. It is read through the hub, and once it was, the
    device has the entities of a camera paired with it instead of those of a
    camera listed apart.
    """
    caplog.set_level(logging.INFO, logger=INTEGRATION_LOGGER)
    listing = deepcopy(fake_device.responses["getChildDeviceList"])
    camera = next(
        entry
        for entry in listed_entries(fake_device.responses, fake_device.dialect)
        if entry["device_id"] == HUB_CAMERA_ID
    )
    _relist(fake_device, _without(HUB_CAMERA_ID))
    _list_apart(
        fake_device,
        next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
        | {key: camera[key] for key in ("device_id", "alias", "mac", "device_model")},
    )
    await setup_integration(hass, mock_config_entry)
    coordinators = mock_config_entry.runtime_data.coordinators
    hub = coordinators[mock_config_entry.runtime_data.device.info.device_id]
    assert coordinators[HUB_CAMERA_ID].device.general
    key = coordinators[HUB_CAMERA_ID].identifier
    assert key == identifier_of(HUB_FIXTURE, HUB_CAMERA_ID)[0]
    apart_ids = {f"{key}_{setting}" for setting in APART_SETTINGS}
    listed_apart = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    assert apart_ids <= {
        entity.unique_id
        for entity in er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
    }
    fake_device.set("getChildDeviceList", listing)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

        assert not coordinators[HUB_CAMERA_ID].device.general
        assert coordinators[HUB_CAMERA_ID].device_id == listed_apart.id
        assert (
            "Setting Garden camera up again, which Hallway hub now lists another way"
            in _coordinator_logs(caplog, logging.INFO)
        )

        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    reload.assert_not_called()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    relayed = coordinators[HUB_CAMERA_ID]
    assert relayed.hub is hub
    assert not relayed.device.general
    assert relayed.last_update_success
    camera_entry = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    assert camera_entry.id == listed_apart.id
    assert relayed.identifier == key
    assert (
        camera_entry.via_device_id
        == device_registry.async_get_device_by_identifier(HUB_DEVICE, ENTRY_ID).id
    )
    unique_ids = {
        entity.unique_id
        for entity in er.async_entries_for_device(
            entity_registry, camera_entry.id, include_disabled_entities=True
        )
    }
    assert unique_ids.isdisjoint(apart_ids)
    assert f"{key}_led" in unique_ids
    assert hass.states.get("switch.garden_camera_led").state == STATE_ON


@pytest.mark.parametrize("fixture_name", ["hub_h200_empty"])
async def test_registry_pruned_once_both_lists_are_complete(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that the list of the cameras a hub lists apart holds the registry too.

    However complete the child list, a list of those cameras cut short
    removes no device from the registry and counts for nothing: the
    devices the entry no longer stands for leave once as many lists of
    both read in full as for a child list alone said so, the first one at
    the setup.
    """
    camera = next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
    _list_apart(fake_device, camera)
    mock_config_entry.add_to_hass(hass)
    former = _former(hass, mock_config_entry)

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    coordinators = mock_config_entry.runtime_data.coordinators
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert GARDEN_APART in coordinators

    _list_apart(fake_device, camera, "noise")
    for _ in range(CHILD_REMOVAL_LISTS):
        await advance(hass, freezer)
    assert device_registry.async_get(former.id) is not None
    assert coordinators[GARDEN_APART].online

    _list_apart(fake_device, camera)
    for _ in range(CHILD_REMOVAL_LISTS - 2):
        await advance(hass, freezer)
        assert device_registry.async_get(former.id) is not None
    await advance(hass, freezer)

    assert device_registry.async_get(former.id) is None
    assert (
        device_registry.async_get_device_by_identifier(
            _linked(mock_config_entry, GARDEN_APART), ENTRY_ID
        )
        is not None
    )


@pytest.mark.parametrize("fixture_name", ["hub_h200_empty"])
async def test_registry_pruned_with_a_section_of_cameras_that_omits_the_list(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the registry of a hub that lists no camera apart and leaves the list out.

    Its section of these cameras without the list is a list read in full,
    so that the devices the entry no longer stands for leave after as many
    complete lists of both as for a child list alone, the first one at the
    setup.
    """
    _list_apart(fake_device)
    fake_device.set(catalog.GENERAL_CAMERAS.method, general_without_list())
    mock_config_entry.add_to_hass(hass)
    former = _former(hass, mock_config_entry)

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(former.id) is not None

    for _ in range(CHILD_REMOVAL_LISTS - 2):
        await advance(hass, freezer)
        assert device_registry.async_get(former.id) is not None
    await advance(hass, freezer)

    assert device_registry.async_get(former.id) is None


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
async def test_record_of_the_cameras_listed_apart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    hass_storage: dict[str, Any],
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the record the entry keeps of the cameras its hub lists apart.

    The setup writes the key of each camera listed apart. A camera stays in
    the record while the client keeps it, out of reach, then while its
    registry device, kept without the hub once the camera is let go,
    carries its link to the hub: it leaves the record once that device is
    deleted. The record is deleted with the entry.
    """
    assert hass_storage[RECORD]["data"] == RECORDED_APART
    _relist_apart(fake_device, _without(GARDEN_APART))

    for _ in range(CHILD_REMOVAL_LISTS):
        await advance(hass, freezer)
        assert hass_storage[RECORD]["data"]["products"] == RECORDED_APART["products"]
    garden = device_registry.async_get_device_by_identifier(
        _linked(init_integration, GARDEN_APART), ENTRY_ID
    )
    assert garden.via_device_id is None
    assert await async_remove_config_entry_device(hass, init_integration, garden)
    device_registry.async_remove_device(garden.id)
    await advance(hass, freezer)
    assert GARDEN_KEY in hass_storage[RECORD]["data"]["inherited"]
    await advance(hass, freezer, REGISTRIES_STORED)
    assert hass_storage[RECORD]["data"] == {
        "products": {PORCH_APART: {"key": PORCH_KEY, "apart": True}},
        "inherited": [],
    }

    assert await hass.config_entries.async_remove(ENTRY_ID)
    await hass.async_block_till_done()
    assert RECORD not in hass_storage


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_record_drops_a_device_of_the_child_list(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a camera recorded as listed apart and now in the child list.

    The device the child list holds is no camera listed apart any more, so
    that only that list can let it go: the record keeps it as a camera of
    the child list, under the key it recorded, which keys its registry
    device.
    """
    key = identifier_of(HUB_FIXTURE, HUB_CAMERA_ID)[0]
    hass_storage[RECORD] = _stored({HUB_CAMERA_ID: (key, True)})

    await setup_integration(hass, mock_config_entry)

    assert hass_storage[RECORD] == _stored({HUB_CAMERA_ID: (key, False)})
    assert device_registry.async_get_device_by_identifier((DOMAIN, key), ENTRY_ID)


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
@pytest.mark.parametrize("missed", [1, CHILD_REMOVAL_LISTS - 1, CHILD_REMOVAL_LISTS])
async def test_device_missed_by_first_lists(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    missed: int,
) -> None:
    """Test a paired device the first complete child lists after a restart miss.

    Its registry entry, its entities and what the user set on them stay
    until the hub lists it again, which brings its coordinator back on that
    same entry, unless every one of as many complete lists as the client
    waits for before it removes a child missed it.
    """
    mock_config_entry.add_to_hass(hass)
    former = _former(hass, mock_config_entry, CLIMATE_ID)
    device_registry.async_update_device(former.id, name_by_user="Pantry")
    entity = entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        f"{_linked(mock_config_entry, CLIMATE_ID)[1]}_temperature",
        config_entry=mock_config_entry,
        device_id=former.id,
    )
    entity_registry.async_update_entity(entity.entity_id, name="Pantry temperature")
    listing = fake_device.responses["get_child_device_list"]
    _relist(fake_device, _without(CLIMATE_ID))

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    for _ in range(missed - 1):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    coordinators = mock_config_entry.runtime_data.coordinators
    assert CLIMATE_ID not in coordinators
    if missed == CHILD_REMOVAL_LISTS:
        assert device_registry.async_get(former.id) is None
        assert entity_registry.async_get(entity.entity_id) is None
        return
    assert device_registry.async_get(former.id).name_by_user == "Pantry"

    fake_device.set("get_child_device_list", listing)
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    for _ in range(CHILD_REMOVAL_LISTS):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    device_entry = coordinators[CLIMATE_ID].async_device_entry()
    assert (device_entry.id, device_entry.name_by_user) == (former.id, "Pantry")
    assert entity_registry.async_get(entity.entity_id).name == "Pantry temperature"


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_device_leaves_without_the_entity_of_another_integration(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the entities on a paired device that leaves the registry.

    The one the hub provided leaves with it. The one another integration has
    on the device stays with its entry, enabled, without device.
    """
    mock_config_entry.add_to_hass(hass)
    former = _former(hass, mock_config_entry, CLIMATE_ID)
    guest = MockConfigEntry(domain="guest")
    guest.add_to_hass(hass)
    provided, foreign = (
        entity_registry.async_get_or_create(
            Platform.SENSOR,
            entry.domain,
            f"{_linked(mock_config_entry, CLIMATE_ID)[1]}_temperature",
            config_entry=entry,
            device_id=former.id,
        ).entity_id
        for entry in (mock_config_entry, guest)
    )
    _relist(fake_device, _without(CLIMATE_ID))

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    for _ in range(CHILD_REMOVAL_LISTS - 1):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert device_registry.async_get(former.id) is None
    assert entity_registry.async_get(provided) is None
    left = entity_registry.async_get(foreign)
    assert (left.config_entry_id, left.device_id, left.disabled_by) == (
        guest.entry_id,
        None,
        None,
    )


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_lists_without_member_after_a_restart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a hub that answers its child list without the list after a restart.

    Such answers tell nothing, not even that the hub has no children: the
    registry entries of the paired devices, their entities and what the user
    set on them stay, however many come, and the devices come back on them
    once the hub lists them again.
    """
    mock_config_entry.add_to_hass(hass)
    former = _former(hass, mock_config_entry, CLIMATE_ID)
    device_registry.async_update_device(former.id, name_by_user="Pantry")
    entity = entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        f"{_linked(mock_config_entry, CLIMATE_ID)[1]}_temperature",
        config_entry=mock_config_entry,
        device_id=former.id,
    )
    entity_registry.async_update_entity(entity.entity_id, name="Pantry temperature")
    method = CHILD_LIST[fake_device.dialect]
    listing = fake_device.responses[method]
    fake_device.set(method, {"start_index": 0, "sum": 0})

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    for _ in range(CHILD_REMOVAL_LISTS + 1):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    coordinators = mock_config_entry.runtime_data.coordinators
    assert len(coordinators) == 1
    assert device_registry.async_get(former.id).name_by_user == "Pantry"
    assert entity_registry.async_get(entity.entity_id).name == "Pantry temperature"

    fake_device.set(method, listing)
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    device_entry = coordinators[CLIMATE_ID].async_device_entry()
    assert (device_entry.id, device_entry.name_by_user) == (former.id, "Pantry")
    assert entity_registry.async_get(entity.entity_id).name == "Pantry temperature"


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
@pytest.mark.parametrize(
    ("recorded", "setting", "gone"),
    [
        pytest.param(True, APART_SETTINGS[0], True, id="recorded"),
        pytest.param(False, APART_SETTINGS[0], True, id="unrecorded"),
        pytest.param(False, "privacy_mode", False, id="unknown"),
    ],
)
async def test_camera_hub_lists_without_member_after_a_restart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    recorded: bool,
    setting: str,
    gone: bool,
) -> None:
    """Test a camera hub that answers its child list without the list after a restart.

    Its list of the cameras it lists apart is complete at each refresh. A
    camera that list held before the restart and no longer holds, which the
    record of the entry names, or an entity only that list feeds when the
    record was lost, loses its entities and its link to the hub once as many
    complete lists of these cameras as the client waits for before it removes
    a child missed it, and keeps its registry device and its place in the
    record. A device neither tells of may be one of the child list, which
    tells nothing: it stays however many lists come, and so does the paired
    device of the child list, with what the user set on it, which comes back
    on the same registry entry once the hub lists it again.
    """
    mock_config_entry.add_to_hass(hass)
    shed_key = _linked(mock_config_entry, SHED_APART)[1]
    shed = _former(hass, mock_config_entry, SHED_APART, camera=True)
    shed_setting = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{shed_key}_{setting}",
        config_entry=mock_config_entry,
        device_id=shed.id,
    )
    former = _former(hass, mock_config_entry, HUB_CLIMATE_ID)
    device_registry.async_update_device(former.id, name_by_user="Pantry")
    entity = entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        f"{_linked(mock_config_entry, HUB_CLIMATE_ID)[1]}_temperature",
        config_entry=mock_config_entry,
        device_id=former.id,
    )
    entity_registry.async_update_entity(entity.entity_id, name="Pantry temperature")
    if recorded:
        hass_storage[RECORD] = _stored({SHED_APART: (shed_key, True)})
    products = RECORDED_APART["products"] | (
        {SHED_APART: {"key": shed_key, "apart": True}} if recorded else {}
    )

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    for _ in range(CHILD_REMOVAL_LISTS - 2):
        await advance(hass, freezer)
        assert device_registry.async_get(shed.id).via_device_id is not None
    for _ in range(2):
        await advance(hass, freezer)
        assert (device_registry.async_get(shed.id).via_device_id is None) is gone
        assert (entity_registry.async_get(shed_setting.entity_id) is None) is gone

    await advance(hass, freezer, REGISTRIES_STORED)
    coordinators = mock_config_entry.runtime_data.coordinators
    assert [*coordinators][1:] == [GARDEN_APART, PORCH_APART]
    assert hass_storage[RECORD]["data"] == {"products": products, "inherited": []}
    assert device_registry.async_get(former.id).name_by_user == "Pantry"
    assert entity_registry.async_get(entity.entity_id).name == "Pantry temperature"

    # The first answer of each child read of that fixture lists the sensor.
    listing = FakeDevice.load(SENSOR_HUB).responses
    for method in (
        CHILD_LIST[fake_device.dialect],
        COMPONENT_LIST[fake_device.dialect],
    ):
        fake_device.set(method, listing[method][0])
    await advance(hass, freezer)

    device_entry = coordinators[HUB_CLIMATE_ID].async_device_entry()
    assert (device_entry.id, device_entry.name_by_user) == (former.id, "Pantry")
    assert entity_registry.async_get(entity.entity_id).name == "Pantry temperature"
    assert hass_storage[RECORD]["data"] == {"products": products, "inherited": []}


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_child_reads_what_its_entities_show(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a sub-GHz device is only asked again for the reads listened to.

    Each read answers once. Afterwards a read is only sent again while an
    entity listens to it, or to a read shown together with it, so that the
    battery powered device is woken for nothing else.
    """
    climate = init_integration.runtime_data.coordinators[CLIMATE_ID]
    child = fake_device.children[CLIMATE_ID]

    def sent() -> list[str]:
        """Return the methods the device ran since the last call, and forget them."""
        methods = [call.method for call in child.calls]
        child.calls.clear()
        return methods

    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert not sent()
    # The two sensors are due together and their reads wait for one another.
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert sorted(sent()) == [
        "get_connect_cloud_state",
        "get_fw_download_state",
        "get_latest_fw",
    ]

    await advance(hass, freezer, timedelta(hours=1))
    assert not sent()

    climate.async_add_listener(lambda: None, catalog.SMART_LATEST_FW)
    climate.async_add_listener(lambda: None, "not a read")
    await advance(hass, freezer, timedelta(hours=1))
    assert sent() == ["get_fw_download_state"]

    climate.async_add_listener(lambda: None, catalog.SMART_CLOUD)
    await advance(hass, freezer, timedelta(hours=1))
    assert sorted(sent()) == ["get_connect_cloud_state", "get_fw_download_state"]


@pytest.mark.parametrize(
    ("fixture_name", "device_id"),
    [(DEFAULT_FIXTURE, None), (HUB_FIXTURE, HUB_CAMERA_ID)],
)
@pytest.mark.parametrize("platforms", [[]])
async def test_camera_reads_what_its_entities_show(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
    device_id: str | None,
) -> None:
    """Test that a camera, reached directly or through a hub, reads what is used.

    With no entity listening to a read, the camera is only asked again for
    its identity and the reads something else uses, such as its privacy
    mode and its memory card. A read is asked for again at the next refresh
    once an entity listens to it, together with the reads its entity shows
    besides, and no longer once nothing listens to it.
    """
    runtime = init_integration.runtime_data
    coordinator = runtime.coordinators[device_id or runtime.device.info.device_id]
    camera = fake_device if device_id is None else fake_device.children[device_id]
    interval = coordinator.update_interval
    assert interval is not None
    answered = {call.method for call in camera.calls}
    firmware = answered & {
        catalog.FIRMWARE_LATEST.method,
        catalog.FIRMWARE_STATUS.method,
        catalog.AUTO_UPGRADE.method,
    }
    optional = {catalog.LED.method, catalog.MOTION_DETECTION.method} | firmware
    assert optional <= answered
    assert catalog.FIRMWARE_STATUS.method in firmware
    # The platforms keep a listener without a read, to create entities.
    coordinator.async_add_listener(lambda: None)

    async def sent() -> set[str]:
        """Refresh the camera at its interval and return the methods it ran."""
        camera.calls.clear()
        await advance(hass, freezer, interval)
        return {call.method for call in camera.calls}

    methods = await sent()
    assert {
        catalog.DEVICE_INFO.method,
        catalog.LENS_MASK.method,
        catalog.STORAGE.method,
    } <= methods
    assert not methods & optional

    unsubscribe = coordinator.async_add_listener(lambda: None, catalog.LED)
    assert (await sent()) & optional == {catalog.LED.method}

    coordinator.async_add_listener(lambda: None, catalog.FIRMWARE_LATEST)
    assert (await sent()) & optional == {catalog.LED.method} | firmware

    unsubscribe()
    assert (await sent()) & optional == firmware


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
@pytest.mark.parametrize("platforms", [[]])
async def test_hub_reads_what_its_entities_show(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a SMART hub keeps its hourly reads for what uses them.

    With no entity listening, the hub is still read its siren settings,
    which its siren plays with, and its clock, which dates the trigger logs
    of its devices, but no longer its LED or its load. A read an entity
    starts listening to is sent once it is due.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]
    hub.async_add_listener(lambda: None)
    hourly = {
        catalog.SMART_ALARM_CONFIG.method,
        catalog.SMART_TIME.method,
        catalog.SMART_LED.method,
        catalog.SMART_DEVICE_LOAD.method,
    }
    assert hourly <= {call.method for call in fake_device.calls}

    async def sent() -> set[str]:
        """Let an hour pass and return the hourly methods the hub ran."""
        fake_device.calls.clear()
        await advance(hass, freezer, timedelta(hours=1))
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        return {call.method for call in fake_device.calls} & hourly

    assert await sent() == {
        catalog.SMART_ALARM_CONFIG.method,
        catalog.SMART_TIME.method,
    }

    hub.async_add_listener(lambda: None, catalog.SMART_LED)
    assert await sent() == {
        catalog.SMART_ALARM_CONFIG.method,
        catalog.SMART_TIME.method,
        catalog.SMART_LED.method,
    }


def test_reads_used_beyond_their_entities_are_shared() -> None:
    """Test that a read something else uses is read whatever listens.

    Every read a module of the Home Assistant layer names, other than as the
    read an entity description listens with, is shared, needed by the client
    itself, or one of the uses checked to serve only the entities of its own
    read or of the read it comes with. Every read shared has such a use, and
    every read that comes with another one is among the uses checked.
    """
    uses = {
        use
        for path in sorted(INTEGRATION.glob("*.py"))
        if path.name not in UNSCANNED_MODULES
        for use in _read_uses(path)
    }

    assert (
        sorted(
            (module, function or "", query.key)
            for module, function, query in uses
            if query not in SHARED_QUERIES | catalog.INTERNAL_QUERIES
            and (module, function, query) not in ENTITY_READS
        )
        == []
    )
    assert {query for *_, query in uses} >= SHARED_QUERIES
    assert uses >= ENTITY_READS
    assert frozenset[TapoKasaQuery]().union(*COMPANION_QUERIES.values()) <= {
        query for *_, query in ENTITY_READS
    }


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_lost_sessions_renewed_quietly(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: TapoKasaConfigEntry,
    wire: KlapWire,
) -> None:
    """Test a hub that forgets its session every other refresh.

    Each refresh logs in at most once, the entities stay available, nothing
    is logged above the information level and the account is not asked for
    again.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]

    for cycle in range(10):
        if not cycle % 2:
            wire.expire()
        start = len(wire.exchanges)
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        assert wire.names()[start:].count(HANDSHAKE1) == (0 if cycle % 2 else 1)
        assert hub.last_update_success
        assert hub.failures == 0

    assert not _coordinator_logs(caplog, logging.WARNING)
    assert not flow_sources(hass)


@pytest.mark.parametrize("battery", [False, True])
async def test_unreachable_device_raises_issue(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    battery: bool,
) -> None:
    """Test a device that does not answer at all for hours.

    A mains powered device raises a repair issue once it has not answered
    for two hours in a row, a refusal counting as an answer, and the issue
    is deleted when the device answers again. A battery powered device
    sleeps most of the time, which raises nothing.
    """
    runtime = init_integration.runtime_data
    runtime.device.info = replace(runtime.device.info, battery_powered=battery)
    issue_id = f"device_unreachable_{ENTRY_ID}"
    identity = fake_device.responses["getDeviceInfo"]
    camera_wire.fail(*[ClientConnectionError()] * 1000)

    await advance(hass, freezer)
    await advance(hass, freezer, timedelta(hours=1, minutes=59))
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    camera_wire._script.clear()
    fake_device.set("getDeviceInfo", [REFUSED, identity])
    await advance(hass, freezer)
    camera_wire.fail(*[ClientConnectionError()] * 1000)
    await advance(hass, freezer)
    await advance(hass, freezer, timedelta(hours=1, minutes=59))
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    await advance(hass, freezer, timedelta(minutes=1))
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    if battery:
        assert issue is None
    else:
        assert issue.translation_key == "device_unreachable"
        assert issue.translation_placeholders == {"name": "Living room camera"}
        assert issue.severity is ir.IssueSeverity.WARNING

    camera_wire._script.clear()
    await advance(hass, freezer)
    assert runtime.coordinators[runtime.device.info.device_id].last_update_success
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    ("fixture_name", "child_id", "name"),
    [
        (DEFAULT_FIXTURE, None, "Living room camera"),
        (HUB_FIXTURE, HUB_CAMERA_ID, "Garden camera"),
    ],
)
async def test_memory_card_issue(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
    child_id: str | None,
    name: str,
) -> None:
    """Test the repair issue of a memory card that does not work.

    A card in a state that is not reported leaves the issue as it is, and
    neither a card that works nor a device without a card has one. Each of
    their states is one the client knows.
    """
    assert sorted(TapoKasaCardStatus) == sorted(SOUND_CARD_STATES)
    device, interval, issue_id = (
        (fake_device, UPDATE_INTERVAL, f"sd_card_{ENTRY_ID}")
        if child_id is None
        else (
            fake_device.children[child_id],
            BATTERY_UPDATE_INTERVAL,
            f"sd_card_{entry_scope(ENTRY_ID, child_id)}",
        )
    )

    _card(device, "abnormal")
    await advance(hass, freezer, interval)
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue.translation_key == "sd_card"
    assert issue.translation_placeholders == {"name": name}
    assert issue.severity is ir.IssueSeverity.WARNING

    _card(device, None)
    await advance(hass, freezer, interval)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    for status in SOUND_CARD_STATES:
        _card(device, status)
        await advance(hass, freezer, interval)
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

        _card(device, "abnormal")
        await advance(hass, freezer, interval)
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("by_hand", [False, True])
async def test_child_let_go_leaves_nothing_behind(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    by_hand: bool,
) -> None:
    """Test a camera of the hub let go while the entry runs.

    The entry lets it go after enough complete lists without it, or as the
    user removes it once the latest complete list missed it. Its repair
    issues leave with it, and its coordinator, shut down at that moment, is
    kept by nothing, not even by the entry, which shuts down each
    coordinator it still holds once as it unloads.
    """
    shutdowns: list[str] = []
    shut_down = TapoKasaCoordinator.async_shutdown

    async def _note_shutdown(coordinator: TapoKasaCoordinator) -> None:
        """Note the device a coordinator shut down stands for."""
        shutdowns.append(coordinator.identifier)
        await shut_down(coordinator)

    issue_id = f"sd_card_{HUB_CAMERA_SCOPE}"
    with patch.object(TapoKasaCoordinator, "async_shutdown", _note_shutdown):
        await setup_integration(hass, mock_config_entry)
        coordinators = mock_config_entry.runtime_data.coordinators
        camera = ref(coordinators[HUB_CAMERA_ID])
        _card(fake_device.children[HUB_CAMERA_ID], "abnormal")
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

        _relist(fake_device, _without(HUB_CAMERA_ID))
        for _ in range(1 if by_hand else CHILD_REMOVAL_LISTS):
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        if by_hand:
            device_entry = device_registry.async_get_device_by_identifier(
                HUB_CAMERA, ENTRY_ID
            )
            assert await async_remove_config_entry_device(
                hass, mock_config_entry, device_entry
            )
            device_registry.async_remove_device(device_entry.id)
            await hass.async_block_till_done()

        assert HUB_CAMERA_ID not in coordinators
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
        assert shutdowns == [HUB_CAMERA_KEY]
        gc.collect()
        assert camera() is None

        assert await hass.config_entries.async_unload(ENTRY_ID)

    assert sorted(shutdowns) == sorted(
        [
            HUB_CAMERA_KEY,
            *(coordinator.identifier for coordinator in coordinators.values()),
        ]
    )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("removal", ["pruned", "by_hand", "unloaded"])
async def test_issues_leave_with_a_device_nothing_stands_for(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    removal: str,
) -> None:
    """Test the repair issues of a camera the hub stopped listing while its entry reloaded.

    Once the entry is set up again, no coordinator stands for the camera,
    so nothing reads its memory card any more: the issue the card raised
    before leaves as the entry lets the camera go after enough complete
    lists, which keeps its registry device without the hub, or as the user
    removes it by hand. The entry loaded allows that at once; not loaded, it
    refuses it while the camera is linked to the hub, and keeps the issue.
    """
    issue_id = f"sd_card_{HUB_CAMERA_SCOPE}"
    await setup_integration(hass, mock_config_entry)
    _card(fake_device.children[HUB_CAMERA_ID], "abnormal")
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    assert await hass.config_entries.async_unload(ENTRY_ID)
    _relist(fake_device, _without(HUB_CAMERA_ID))
    if removal != "unloaded":
        assert await hass.config_entries.async_setup(ENTRY_ID)
        await hass.async_block_till_done()
        assert HUB_CAMERA_ID not in mock_config_entry.runtime_data.coordinators
    device_entry = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    assert device_entry is not None
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    if removal == "pruned":
        for _ in range(CHILD_REMOVAL_LISTS):
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        assert device_registry.async_get(device_entry.id).via_device_id is None
    else:
        if removal == "unloaded":
            refusal = await _async_refused_removal(
                hass, mock_config_entry, device_entry
            )
            assert refusal.translation_key == "remove_paired_camera"
            assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
            device_entry = device_registry.async_update_device(
                device_entry.id, via_device_id=None
            )
        assert await async_remove_config_entry_device(
            hass, mock_config_entry, device_entry
        )

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("release", ["by_hand", "held"])
async def test_child_let_go_while_its_refresh_waits(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
    release: str,
) -> None:
    """Test a camera of the hub let go while one of its refreshes waits for the answer.

    The user removes the camera once the hub no longer lists it, or the hub
    leaves it to a config entry of its own that reaches it, for which a
    coordinator that reads nothing of the camera itself replaces the one
    let go at the next relay. The answer that comes afterwards still reports the unhealthy
    memory card, but the repair issue deleted as the camera left is not
    raised again, and the entry gets no registry device of the camera back.
    """
    runtime = init_integration.runtime_data
    camera = fake_device.children[HUB_CAMERA_ID]
    issue_id = f"sd_card_{HUB_CAMERA_SCOPE}"
    _card(camera, "abnormal")
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    if release == "by_hand":
        _relist(fake_device, _without(HUB_CAMERA_ID))
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    gate = fake_device.gate(HUB_CAMERA_ID)
    waiting = runtime.coordinators[HUB_CAMERA_ID]
    refresh = hass.async_create_task(waiting.async_refresh())
    await until_held(fake_device)

    if release == "by_hand":
        device_entry = device_registry.async_get_device_by_identifier(
            HUB_CAMERA, ENTRY_ID
        )
        assert await async_remove_config_entry_device(
            hass, init_integration, device_entry
        )
        device_registry.async_remove_device(device_entry.id)
        assert HUB_CAMERA_ID not in runtime.coordinators
    else:
        (own := _camera_entry(camera)).add_to_hass(hass)
        own.mock_state(hass, ConfigEntryState.LOADED)
        hub = runtime.coordinators[runtime.device.info.device_id]
        for _ in range(2):
            await hub._async_relay()
        assert runtime.coordinators[HUB_CAMERA_ID] is not waiting
        assert runtime.coordinators[HUB_CAMERA_ID].held
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    gate.set()
    await refresh
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID) is None


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_hub_running_out_of_time_keeps_readings(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    wire: KlapWire,
) -> None:
    """Test a hub read every few seconds whose refresh runs out of time once.

    Each attempt of the refresh waits for the whole time limit, so that it
    fails long after the interval of the hub. The hub and the devices paired
    with it stay available all the same, and the next refresh succeeds.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]
    notified: list[bool] = []
    climate = runtime.coordinators[CLIMATE_ID]
    climate.async_add_listener(lambda: notified.append(climate.online))

    def time_out(answer: bytes) -> bytes:
        """Let the time limit of the exchange pass, then fail it."""
        freezer.tick(timedelta(seconds=DEFAULT_TIMEOUT))
        raise TimeoutError

    wire.fail(REQUEST, *[time_out] * (DEFAULT_RETRIES + 1))
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert hub.failures == 1
    assert hub.last_update_success
    assert isinstance(hub.last_exception, TapoKasaTimeoutError)
    assert climate.online
    assert not notified

    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert hub.failures == 0
    assert hub.last_update_success
    assert climate.online
    assert not notified


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_devices_read_at_their_pace_while_hub_publishes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that what a hub publishes at each refresh leaves the reads of its devices alone.

    The hub lists every paired device with another signal strength at each
    of its refreshes, which each device publishes at once. The reads of the
    devices themselves still run once within their own interval, every
    device taking its turn for its slow reads in the same cycle.
    """
    listing = fake_device.responses["get_child_device_list"]
    polls = count()

    def changing(params: object) -> JsonObject:
        """Return the child list, every device with a new signal strength."""
        rssi = -40 - next(polls) % 20
        return listing | {
            catalog.CHILD_LIST_KEY: [
                entry | {"rssi": rssi} for entry in listing[catalog.CHILD_LIST_KEY]
            ]
        }

    fake_device.set("get_child_device_list", changing)
    children = fake_device.children.values()
    published: list[None] = []
    for coordinator in init_integration.runtime_data.coordinators.values():
        if coordinator.hub is not None:
            coordinator.async_add_listener(lambda: published.append(None))
    for child in children:
        child.calls.clear()

    for _ in range(
        (BATTERY_UPDATE_INTERVAL + timedelta(seconds=10)) // HUB_UPDATE_INTERVAL
    ):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert len(published) >= BATTERY_UPDATE_INTERVAL // HUB_UPDATE_INTERVAL
    assert sorted(call.method for child in children for call in child.calls) == (
        sorted(SLOW_READS * len(children))
    )


async def _advance_until_sent(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device: FakeDevice,
    method: str,
    sent: int,
) -> None:
    """Refresh at the interval of a battery powered device until it ran a method enough.

    Two devices whose reads are due together take their turns, so a read
    may wait for one more interval. The test fails when the method was not
    run that many times in time.
    """
    for _ in range(4):
        if len(device.requests(method)) >= sent:
            break
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert len(device.requests(method)) == sent


@pytest.mark.parametrize("fixture_name", [FULL_HUB])
@pytest.mark.parametrize("platforms", [[Platform.SENSOR]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_usage_read_again_after_time_out(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the usage of a battery light switch whose first read runs out of time.

    Nothing is shown until the next read answers, which creates the usage
    sensors, and the read goes on at its interval afterwards.
    """
    porch = fake_device.children[PORCH_ID]
    usage = porch.responses[USAGE_READ]
    assert isinstance(usage, dict)
    later = {"time_usage": usage["time_usage"] | {"today": 7}}
    porch.set(USAGE_READ, [_never_answered, usage, later])
    coordinator = init_integration.runtime_data.coordinators[PORCH_ID]

    await _advance_until_sent(hass, freezer, porch, USAGE_READ, 1)
    assert coordinator.last_update_success
    assert all(hass.states.get(entity_id) is None for entity_id in USAGE_SENSORS)

    await _advance_until_sent(hass, freezer, porch, USAGE_READ, 2)
    assert tuple(hass.states.get(entity_id).state for entity_id in USAGE_SENSORS) == (
        tuple(
            str(usage["time_usage"][period]) for period in ("today", "past7", "past30")
        )
    )

    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert len(porch.requests(USAGE_READ)) == 3
    assert hass.states.get(USAGE_SENSORS[0]).state == "7"


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(_never_answered, id="time_out"),
        pytest.param(SMART_NO_SUCH_METHOD, id="unknown_method"),
    ],
)
async def test_relayed_read_failure_keeps_hub(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    wire: KlapWire,
    fake_device: FakeDevice,
    answer: Callable[..., JsonObject] | int,
) -> None:
    """Test a read relayed to a paired device that fails.

    The device runs out of time, or does not have the method. Its read is
    held back, the device and its hub stay available with the values they
    had, the session of the hub is kept, the entry is not reloaded, and the
    next refresh of the hub comes on time.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]
    climate = runtime.coordinators[CLIMATE_ID]
    child = fake_device.children[CLIMATE_ID]
    child.set("get_latest_fw", answer)
    entry = climate.data.get(catalog.CHILD_ENTRY)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        for _ in range(4):
            handshakes = wire.names().count(HANDSHAKE1)
            await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
            if child.requests("get_latest_fw"):
                break
        polls = len(fake_device.requests("get_device_info"))
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    reload.assert_not_called()
    assert len(child.requests("get_latest_fw")) == 1
    assert wire.names().count(HANDSHAKE1) == handshakes
    assert len(fake_device.requests("get_device_info")) == polls + 1
    assert climate.device.backoff[catalog.SMART_LATEST_FW.key].failures == 1
    assert hub.last_update_success
    assert climate.last_update_success
    assert climate.online
    assert climate.data.get(catalog.CHILD_ENTRY) == entry


@pytest.mark.parametrize("fixture_name", [FULL_HUB])
@pytest.mark.parametrize("platforms", [[Platform.SENSOR]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reads_follow_enabled_entities_across_reloads(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a read whose every entity the user disables, then enables again.

    Once the entry reloaded without them, the read is sent once, to learn
    what the device answers, and no longer afterwards; once it reloaded with
    them again, the read is sent at each interval.
    """
    porch = fake_device.children[PORCH_ID]

    async def reload(disabled_by: er.RegistryEntryDisabler | None) -> int:
        """Set whether the usage sensors are disabled, reload, and return the reads so far."""
        for entity_id in USAGE_SENSORS:
            entity_registry.async_update_entity(entity_id, disabled_by=disabled_by)
        await hass.config_entries.async_reload(ENTRY_ID)
        await hass.async_block_till_done()
        return len(porch.requests(USAGE_READ))

    await _advance_until_sent(hass, freezer, porch, USAGE_READ, 1)
    assert hass.states.get(USAGE_SENSORS[0]) is not None

    sent = await reload(er.RegistryEntryDisabler.USER)
    await _advance_until_sent(hass, freezer, porch, USAGE_READ, sent + 1)
    for _ in range(3):
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert len(porch.requests(USAGE_READ)) == sent + 1
    assert hass.states.get(USAGE_SENSORS[0]) is None

    sent = await reload(None)
    await _advance_until_sent(hass, freezer, porch, USAGE_READ, sent + 1)
    for extra in range(1, 3):
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
        assert len(porch.requests(USAGE_READ)) == sent + 1 + extra
    assert hass.states.get(USAGE_SENSORS[0]) is not None


@pytest.mark.parametrize("fixture_name", [SMART_HUB])
@pytest.mark.usefixtures("secret_hunt")
async def test_session_taken_by_another_client(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: TapoKasaConfigEntry,
    wire: KlapWire,
    fake_device: FakeDevice,
) -> None:
    """Test a hub whose session another client takes at every refresh, then no longer.

    The session is lost during a write one refresh and during the scheduled
    read of the hub the next one. The read that meets the lost session is
    sent again once, on a new session; the write runs once. Each refresh
    logs in once, and the client logs at debug level one line for the lost
    session and one for the new one, and nothing once the session holds.
    The entities stay available, nothing is logged at the information level
    or above and the account is not asked for again.
    """
    runtime = init_integration.runtime_data
    hub = runtime.coordinators[runtime.device.info.device_id]

    for cycle in range(12):
        start, records = len(wire.exchanges), len(caplog.records)
        polls = len(fake_device.requests("get_device_info"))
        lost = cycle < 10
        if lost and not cycle % 2:
            writes = len(fake_device.writes())
            wire.fail(REQUEST, HTTPStatus.FORBIDDEN)
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SERVICE_TURN_OFF if cycle % 4 else SERVICE_TURN_ON,
                {ATTR_ENTITY_ID: AUTO_UPDATE_SWITCH},
                blocking=True,
            )
            assert [
                (exchange.name, exchange.status)
                for exchange in wire.exchanges[start : start + 2]
            ] == [(REQUEST, HTTPStatus.FORBIDDEN), (HANDSHAKE1, HTTPStatus.OK)]
            assert len(fake_device.writes()) == writes + 1
        elif lost:
            wire.fail(REQUEST, HTTPStatus.FORBIDDEN)
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        if lost and cycle % 2:
            assert [
                (exchange.name, exchange.status)
                for exchange in wire.exchanges[start : start + 4]
            ] == [
                (REQUEST, HTTPStatus.FORBIDDEN),
                (HANDSHAKE1, HTTPStatus.OK),
                (HANDSHAKE2, HTTPStatus.OK),
                (REQUEST, HTTPStatus.OK),
            ]
        if not lost or cycle % 2:
            assert len(fake_device.requests("get_device_info")) == polls + 1
        assert [exchange.status for exchange in wire.exchanges[start:]].count(
            HTTPStatus.FORBIDDEN
        ) == int(lost)
        assert wire.names()[start:].count(HANDSHAKE1) == int(lost)
        assert _session_lines(caplog, records) == (["lost", "opened"] if lost else [])
        assert hub.last_update_success
        assert hub.failures == 0

    assert hass.states.get(AUTO_UPDATE_SWITCH).state != STATE_UNAVAILABLE
    assert not _package_logs(caplog, logging.INFO)
    assert not flow_sources(hass)


async def test_outage_starts_over_after_silence(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the outage of a device that nothing tried for a while.

    Failures to reach the device more than the delay of the repair issue
    apart tell nothing about the time between them, so the outage starts
    over. A refusal ends the outage and leaves the issue, which a success
    deletes.
    """
    mock_config_entry.add_to_hass(hass)
    issue_id = f"device_unreachable_{ENTRY_ID}"

    def fail(err: TapoKasaError | None = TapoKasaConnectionError()) -> None:
        """Report what reaching the device gave."""
        async_follow_reachability(
            hass, err, entry_id=mock_config_entry.entry_id, name=mock_config_entry.title
        )

    fail()
    freezer.tick(timedelta(hours=2, seconds=1))
    fail()
    freezer.tick(timedelta(hours=1))
    fail()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    freezer.tick(timedelta(hours=1))
    fail()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    fail(TapoKasaDeviceError(code=REFUSED))
    freezer.tick(timedelta(hours=1, minutes=59))
    fail()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    fail(None)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


# Config entry of the integration that sets up on its own the camera paired
# with the hub of the camera family, which it reaches directly at an address
# no fixture holds, so that the hunt for identifiers in the log leaves it
# alone, and a MAC address no hub reports.
CAMERA_ENTRY_ID: Final = "01KTAPOKASATESTENTRY000002"
CAMERA_HOST: Final = "192.0.2.43"
UNREPORTED_MAC: Final = "02:00:00:00:99:43"


def _camera_connection(camera: FakeDevice) -> tuple[str, str]:
    """Return the connection by which a camera paired with the hub is registered."""
    return dr.CONNECTION_NETWORK_MAC, dr.format_mac(camera.identity["mac"])


def _camera_entry(
    camera: FakeDevice, mac: str | None = None, device_id: str | None = None
) -> MockConfigEntry:
    """Return the config entry of a camera paired with the hub, set up on its own.

    The entry reaches the camera directly and keeps what the config flow
    stores of it: the MAC address the camera reports, in another form,
    unless another address is given, and the kind and the identifier the
    camera reports at login, unless another identifier is given. An entry
    given an identifier knows the camera by an address no hub reports
    unless another one is given, so that the identifier alone tells the
    camera.
    """
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=CAMERA_ENTRY_ID,
        unique_id=(
            mac
            if mac is not None
            else UNREPORTED_MAC
            if device_id is not None
            else _camera_connection(camera)[1]
        ),
        title=camera.identity["device_alias"],
        data=entry_data(
            camera,
            TapoKasaEncryption.PASSTHROUGH,
            **{CONF_HOST: CAMERA_HOST},
            **({} if device_id is None else {CONF_DEVICE_ID: device_id}),
        ),
    )


@pytest.fixture(name="kept_id", params=[False, True], ids=["mac", "device_id"])
def kept_id_fixture(
    request: pytest.FixtureRequest, fake_device: FakeDevice
) -> str | None:
    """Return the identifier the entry of the camera is given, if it holds the camera by it alone.

    The entry holds the camera either as the config flow creates it, by the
    MAC address and the identifier the camera reports, both of which the
    hub lists the camera with, or by the identifier alone, which the hub
    lists the camera under with the MAC address of the hub itself, as some
    camera hub firmware does, so that the identifier is the only match.
    """
    if not request.param:
        return None
    _listed_with_the_hub_mac(fake_device)
    return fake_device.children[HUB_CAMERA_ID].device_id


def _camera_wire(
    aioclient_mock: AiohttpClientMocker, wires: list[object], camera: FakeDevice
) -> PassthroughWire:
    """Let the entry of the camera reach it directly, at its own address."""
    wire = PassthroughWire(aioclient_mock, camera, host=CAMERA_HOST)
    wires.append(wire)
    return wire


def _relayed(hub: FakeDevice, device_id: str) -> int:
    """Return how many requests the hub relayed to one of its children."""
    return sum(f'"{device_id}"' in dumps(request) for request in hub.relays())


async def _set_up_camera_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
    camera: FakeDevice,
    device_id: str | None = None,
) -> dr.DeviceEntry:
    """Set up a camera paired with the hub in a config entry of its own.

    The entry keeps the identifier given, or else the one the camera
    reports. Return the registry device of the camera in that entry.
    """
    _camera_wire(aioclient_mock, wires, camera)
    await setup_integration(hass, _camera_entry(camera, device_id=device_id))
    entry = hass.config_entries.async_get_entry(CAMERA_ENTRY_ID)
    assert entry is not None
    assert entry.state is ConfigEntryState.LOADED
    device_entry = dr.async_get(hass).async_get_device_by_identifier(
        _root(entry), CAMERA_ENTRY_ID
    )
    assert device_entry is not None
    return device_entry


def _holders(
    device_registry: dr.DeviceRegistry, connection: tuple[str, str]
) -> dict[str, dr.DeviceEntry]:
    """Return the registry devices known by a connection, by config entry."""
    return {
        device_entry.config_entry_id: device_entry
        for device_entry in device_registry.async_get_devices(connections={connection})
    }


def _entry_entities(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, entry_id: str
) -> dict[str, tuple[er.RegistryEntry, str | None]]:
    """Return the registered entities of a config entry, with their states."""
    return {
        entity.entity_id: (
            entity,
            None
            if (state := hass.states.get(entity.entity_id)) is None
            else state.state,
        )
        for entity in er.async_entries_for_config_entry(entity_registry, entry_id)
    }


def _available(hass: HomeAssistant, entity_ids: set[str]) -> bool:
    """Tell whether entities show states, none of them unavailable.

    The entities disabled by default have no state.
    """
    states = {
        None if (state := hass.states.get(entity_id)) is None else state.state
        for entity_id in entity_ids
    }
    return STATE_ON in states and STATE_UNAVAILABLE not in states


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("unpaired", [False, True], ids=["unlisted", "unpaired"])
@pytest.mark.parametrize("shared", [True, False], ids=["shared", "alone"])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_the_hub_drops_stays_in_its_own_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    unpaired: bool,
    shared: bool,
    kept_id: str | None,
) -> None:
    """Test a camera the hub drops, whether another entry sets it up on its own.

    Without another entry, the hub entry gives the camera a device, linked
    to the hub, which loses its entities and its link to the hub once the
    hub lets the camera go, after enough complete lists without it or at
    the first one after it unpaired the camera, and stays, as the device of
    a camera does. The device is known by the MAC address the hub lists the
    camera with, and by none when it is the address of the hub. Another
    entry that sets the camera up on its own owns its device, known by the
    address that entry is known by: the hub keeps a coordinator for the
    camera that reads nothing and adds no entity,
    which links that device to the hub until the hub lets the camera go,
    and the entities of the other entry stay as they were, available,
    whatever the hub lists, without any warning of the registry.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    connection = _camera_connection(camera)
    other = (
        await _set_up_camera_entry(hass, aioclient_mock, wires, camera, kept_id)
        if shared
        else None
    )
    others = _entry_entities(hass, entity_registry, CAMERA_ENTRY_ID)
    assert _available(hass, set(others)) is shared
    await setup_integration(hass, mock_config_entry)
    runtime = mock_config_entry.runtime_data
    hub_entry = device_registry.async_get_device_by_identifier(HUB_DEVICE, ENTRY_ID)
    assert hub_entry is not None
    assert runtime.coordinators[HUB_CAMERA_ID].held is shared
    (camera_entry,) = device_registry.async_get_devices(identifiers={HUB_CAMERA})
    assert camera_entry.via_device_id == hub_entry.id
    owner = ENTRY_ID if other is None else CAMERA_ENTRY_ID
    assert _holders(device_registry, connection) == (
        {owner: camera_entry} if kept_id is None else {}
    )
    hub_entities = [
        entity
        for entity in er.async_entries_for_device(
            entity_registry, camera_entry.id, include_disabled_entities=True
        )
        if entity.config_entry_id == ENTRY_ID
    ]
    if other is not None:
        assert camera_entry.id == other.id
        assert not hub_entities
    else:
        assert camera_entry.connections == ({connection} if kept_id is None else set())
        assert hub_entities

    if unpaired:
        fake_device.set("removeChildDeviceList", 0)
        await runtime.device.async_remove_child(HUB_CAMERA_ID)
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    else:
        _relist(fake_device, _without(HUB_CAMERA_ID))
        for _ in range(CHILD_REMOVAL_LISTS):
            assert device_registry.async_get(camera_entry.id) == camera_entry
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert HUB_CAMERA_ID not in runtime.coordinators
    assert HUB_CAMERA_ID not in {
        child.info.device_id for child in runtime.device.children
    }
    kept = device_registry.async_get(camera_entry.id)
    assert (kept.config_entry_id, kept.via_device_id) == (
        camera_entry.config_entry_id,
        None,
    )
    assert not [
        entity.entity_id
        for entity in hub_entities
        if entity_registry.async_get(entity.entity_id) is not None
        or hass.states.get(entity.entity_id) is not None
    ]
    assert _holders(device_registry, connection) == (
        {owner: kept} if kept_id is None else {}
    )
    assert _entry_entities(hass, entity_registry, CAMERA_ENTRY_ID) == others
    assert device_registry.async_get_device_by_identifier(HUB_DEVICE, ENTRY_ID)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("shared", [True, False], ids=["shared", "alone"])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_pruned_from_the_hub_stays_in_its_own_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    shared: bool,
) -> None:
    """Test a camera the hub forgot while Home Assistant was stopped.

    The device of the camera is still linked to the hub, with an entity of
    the hub entry. Once enough complete lists missed the camera, the device
    loses that entity and its link to the hub and stays, as the device of a
    camera does, with the entry that holds it: the one of the hub, or that of
    the camera set up on its own, whose entities stay as they were.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    connection = _camera_connection(camera)
    fake_device._unpair(HUB_CAMERA_ID)
    other = (
        await _set_up_camera_entry(hass, aioclient_mock, wires, camera)
        if shared
        else None
    )
    others = _entry_entities(hass, entity_registry, CAMERA_ENTRY_ID)
    mock_config_entry.add_to_hass(hass)
    owner = CAMERA_ENTRY_ID if shared else ENTRY_ID
    former = _former(hass, mock_config_entry, HUB_CAMERA_ID, HUB_CAMERA_KEY, owner)
    assert other is None or former.id == other.id
    # The hub alone relays it, which no other entry provides.
    listed = entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        f"{HUB_CAMERA_KEY}_battery",
        config_entry=mock_config_entry,
        device_id=former.id,
    )
    assert _holders(device_registry, connection) == {owner: former}

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    for _ in range(CHILD_REMOVAL_LISTS - 1):
        assert device_registry.async_get(former.id).via_device_id is not None
        assert entity_registry.async_get(listed.entity_id) is not None
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    kept = device_registry.async_get(former.id)
    assert kept.via_device_id is None
    assert entity_registry.async_get(listed.entity_id) is None
    assert _holders(device_registry, connection) == {owner: kept}
    assert _entry_entities(hass, entity_registry, CAMERA_ENTRY_ID) == others


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_held_by_its_own_entry_left_alone_by_the_hub(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    kept_id: str | None,
) -> None:
    """Test that the hub sends nothing to a camera another entry sets up on its own.

    The other entry reaches the camera directly, here a copy that keeps its
    former identity. The hub keeps a coordinator for the camera that reads
    nothing: the camera the hub relays to never runs a request, whatever
    its identity becomes and however long the hub runs. The device of the
    other entry stays in that entry, linked to the hub, and follows the
    identity its own entry reads.
    """
    other = await _set_up_camera_entry(
        hass,
        aioclient_mock,
        wires,
        FakeDevice.load(HUB_FIXTURE).children[HUB_CAMERA_ID],
        kept_id,
    )
    await setup_integration(hass, mock_config_entry)
    child = fake_device.children[HUB_CAMERA_ID]
    child.set("getDeviceInfo", _renamed(child, "Porch camera", "1.3.0"))

    for _ in range(ROUNDS):
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)

    assert child.calls == []
    assert _relayed(fake_device, HUB_CAMERA_ID) == 0
    assert fake_device.relays()
    held = mock_config_entry.runtime_data.coordinators[HUB_CAMERA_ID]
    assert held.held
    assert held.update_interval is None
    assert device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID) is None
    device_entry = device_registry.async_get(other.id)
    assert HUB_CAMERA in device_entry.identifiers
    assert (
        device_entry.config_entry_id,
        device_entry.via_device_id,
        device_entry.name,
        device_entry.sw_version,
    ) == (
        CAMERA_ENTRY_ID,
        device_registry.async_get_device_by_identifier(HUB_DEVICE, ENTRY_ID).id,
        other.name,
        other.sw_version,
    )


def _camera_entities(
    entity_registry: er.EntityRegistry, device_entry: dr.DeviceEntry
) -> dict[str, er.RegistryEntry]:
    """Return the registry entries of the entities of a registry device, by unique id."""
    return {
        entity.unique_id: entity
        for entity in er.async_entries_for_device(
            entity_registry, device_entry.id, include_disabled_entities=True
        )
    }


def _give_to_its_entry(device_registry: dr.DeviceRegistry) -> None:
    """Give the device of the camera of the hub to the entry of the camera."""
    (device,) = device_registry.async_get_devices(identifiers={HUB_CAMERA})
    device_registry.async_update_device(device.id, new_config_entry_id=CAMERA_ENTRY_ID)


def _kept(entity: er.RegistryEntry) -> tuple[object, ...]:
    """Return what the registry keeps of an entity it gives back."""
    return entity.id, entity.name, entity.disabled_by, entity.config_entry_id


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("first", [ENTRY_ID, CAMERA_ENTRY_ID], ids=["hub", "camera"])
@pytest.mark.parametrize("stale", [False, True], ids=["clean", "stale"])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_held_by_its_own_entry_from_the_start(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    first: str,
    stale: bool,
    kept_id: str | None,
) -> None:
    """Test a camera that has an entry of its own when Home Assistant starts.

    Both entries are set up together, in either order. The entry of the
    camera owns its device once it connects, which a device of the camera
    that the hub entry registered before becomes, with its id, and takes over
    its entity, whatever the hub knows the camera by. A hub set up first relays
    the camera until then, on that device, which it restores when the user
    deleted it, while a camera set up first gets another one. The deleted
    entity comes back when the entry of the camera connects once the hub
    linked its device, which the threads that draw the keys of the logins
    decide. Within two refreshes, the hub keeps listing the camera with a
    coordinator for it that links that device to the hub and relays
    nothing to the camera. The entry of the camera keeps its entities
    available.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    _camera_wire(aioclient_mock, wires, camera)
    camera_entry = _camera_entry(camera, device_id=kept_id)
    for entry in (
        (mock_config_entry, camera_entry)
        if first == ENTRY_ID
        else (camera_entry, mock_config_entry)
    ):
        entry.add_to_hass(hass)
    key = HUB_CAMERA_KEY if kept_id is None else None
    former = _former(hass, mock_config_entry, HUB_CAMERA_ID, key, camera=True)
    led = entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"{key or HUB_CAMERA[1]}_led",
        config_entry=mock_config_entry,
        device_id=former.id,
    )
    if not stale:
        device_registry.async_remove_device(former.id)

    await hass.config_entries.async_setup(first)
    await hass.async_block_till_done()
    for _ in range(2):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert camera_entry.state is ConfigEntryState.LOADED
    runtime = mock_config_entry.runtime_data
    assert runtime.coordinators[HUB_CAMERA_ID].held
    assert HUB_CAMERA_ID in {child.info.device_id for child in runtime.device.children}
    (own,) = device_registry.async_get_devices(identifiers={HUB_CAMERA})
    assert (own.config_entry_id, own.via_device_id) == (
        CAMERA_ENTRY_ID,
        device_registry.async_get_device_by_identifier(HUB_DEVICE, ENTRY_ID).id,
    )
    assert _root(camera_entry) in own.identifiers
    assert (own.id == former.id) is (stale or first == ENTRY_ID)
    taken = entity_registry.async_get(led.entity_id)
    assert (taken is None and not stale) or (
        taken.id,
        taken.unique_id,
        taken.config_entry_id,
    ) == (led.id, f"{camera_entry.unique_id}_led", CAMERA_ENTRY_ID)
    others = _entry_entities(hass, entity_registry, CAMERA_ENTRY_ID)
    assert _available(hass, set(others))
    relayed = _relayed(fake_device, HUB_CAMERA_ID)
    for _ in range(ROUNDS):
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert _relayed(fake_device, HUB_CAMERA_ID) == relayed
    assert runtime.coordinators[HUB_CAMERA_ID].held
    assert _entry_entities(hass, entity_registry, CAMERA_ENTRY_ID).keys() == (
        others.keys()
    )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_handed_over_to_an_entry_added_then_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    kept_id: str | None,
) -> None:
    """Test a camera the hub relays for until an entry of its own comes, then goes.

    The entry added for the camera takes its device once it connects, with
    its id and the name the user gave it, without a reload of the hub
    entry, whose entities on it leave once the entry of the camera gave up
    the reads the camera refuses. Within two refreshes, the hub entry
    hands the camera to that entry and keeps a coordinator for it that
    relays nothing, while the hub and the sensor keep their devices and
    coordinators. Once that entry is removed, the device goes back to the
    hub entry, which takes the camera back: the registry gives back its
    entities, with their entity ids and settings, and the hub relays to it
    again.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    caplog.set_level(logging.INFO)
    await setup_integration(hass, mock_config_entry)
    runtime = mock_config_entry.runtime_data
    root, sensor = (
        runtime.coordinators[device_id]
        for device_id in (runtime.device.info.device_id, HUB_SENSOR_ID)
    )
    hub_entry = device_registry.async_get_device_by_identifier(HUB_DEVICE, ENTRY_ID)
    camera_entry = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    device_registry.async_update_device(camera_entry.id, name_by_user="Front lawn")
    entities = _camera_entities(entity_registry, camera_entry)
    renamed = next(iter(entities.values()))
    entity_registry.async_update_entity(renamed.entity_id, name="Lawn light")
    entities = _camera_entities(entity_registry, camera_entry)
    entity_ids = {unique_id: entity.entity_id for unique_id, entity in entities.items()}
    assert _available(hass, set(entity_ids.values()))
    _camera_wire(aioclient_mock, wires, camera)
    own = _camera_entry(camera, device_id=kept_id)

    await hass.config_entries.async_add(own)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert own.state is ConfigEntryState.LOADED
    moved = device_registry.async_get(camera_entry.id)
    assert (moved.config_entry_id, moved.name_by_user) == (
        CAMERA_ENTRY_ID,
        "Front lawn",
    )
    for _ in range(2):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert [*runtime.coordinators.values()][:2] == [root, sensor]
    assert runtime.coordinators[HUB_CAMERA_ID].held
    assert HUB_CAMERA_ID in {child.info.device_id for child in runtime.device.children}
    assert device_registry.async_get(hub_entry.id) == hub_entry
    assert device_registry.async_get(camera_entry.id).via_device_id == hub_entry.id
    assert (
        "Handing Garden camera to its own entry, Hallway hub keeps adding what it "
        "lists of it" in caplog.text
    )
    relayed = _relayed(fake_device, HUB_CAMERA_ID)
    for _ in range(GIVE_UP_REFUSALS):
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert _relayed(fake_device, HUB_CAMERA_ID) == relayed
    assert sensor.last_update_success
    assert not [
        entity
        for entity in _camera_entities(entity_registry, moved).values()
        if entity.config_entry_id == ENTRY_ID
    ]

    await hass.config_entries.async_remove(CAMERA_ENTRY_ID)
    await hass.async_block_till_done(wait_background_tasks=True)
    for _ in range(2):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert "Handing Front lawn back to Hallway hub, which lists it" in caplog.text
    assert (
        "Taking Garden camera back from its own entry, Hallway hub lists it"
        in caplog.text
    )
    back = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    assert back is not None
    assert (back.id, back.name_by_user, back.via_device_id, back.connections) == (
        camera_entry.id,
        "Front lawn",
        hub_entry.id,
        {(dr.CONNECTION_NETWORK_MAC, own.unique_id)},
    )
    returned = _camera_entities(entity_registry, back)
    assert {
        unique_id: entity.entity_id for unique_id, entity in returned.items()
    } == entity_ids
    assert {unique_id: _kept(entity) for unique_id, entity in returned.items()} == {
        unique_id: _kept(entity) for unique_id, entity in entities.items()
    }
    assert runtime.coordinators[HUB_CAMERA_ID].hub is root
    assert not runtime.coordinators[HUB_CAMERA_ID].held
    assert _relayed(fake_device, HUB_CAMERA_ID) > relayed
    assert _available(hass, set(entity_ids.values()))


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_held_by_its_own_entry_unless_disabled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    kept_id: str | None,
) -> None:
    """Test the hub following the entry of its camera through every state.

    While the setup of the entry fails, and while it is disabled, whether
    its setup failed or not, the hub entry owns the device of the camera,
    with the registry entries of its entities, and relays to the camera:
    the hub reaches it in place of the entry. Once the entry is set up, and
    once it is unloaded, the entry owns that device, and the hub keeps a
    coordinator for the camera that relays nothing. The hub follows each
    change within two of its refreshes.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    await setup_integration(hass, mock_config_entry)
    runtime = mock_config_entry.runtime_data
    hub_entry = device_registry.async_get_device_by_identifier(HUB_DEVICE, ENTRY_ID)
    camera_entry = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    entities = {
        unique_id: _kept(entity)
        for unique_id, entity in _camera_entities(entity_registry, camera_entry).items()
    }
    wire = _camera_wire(aioclient_mock, wires, camera)
    wire.fail_login(*[ClientConnectionError()] * 1000)
    entry = _camera_entry(camera, device_id=kept_id)

    async def check(state: ConfigEntryState, *, held: bool) -> None:
        """Check the state of the entry of the camera and what the hub does.

        The hub follows the entry within two of its refreshes, then relays
        to the camera at its refreshes unless the entry holds it.
        """
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.state is state
        for _ in range(2):
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        assert runtime.coordinators[HUB_CAMERA_ID].held is held
        device_entry = device_registry.async_get(camera_entry.id)
        assert (device_entry.config_entry_id, device_entry.via_device_id) == (
            CAMERA_ENTRY_ID if held else ENTRY_ID,
            hub_entry.id,
        )
        relayed = _relayed(fake_device, HUB_CAMERA_ID)
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
        assert (_relayed(fake_device, HUB_CAMERA_ID) == relayed) is held
        if not held:
            assert {
                unique_id: _kept(entity)
                for unique_id, entity in _camera_entities(
                    entity_registry, device_entry
                ).items()
                if entity.config_entry_id == ENTRY_ID
            } == entities

    await hass.config_entries.async_add(entry)
    await check(ConfigEntryState.SETUP_RETRY, held=False)
    await hass.config_entries.async_set_disabled_by(
        CAMERA_ENTRY_ID, ConfigEntryDisabler.USER
    )
    await check(ConfigEntryState.NOT_LOADED, held=False)
    await hass.config_entries.async_set_disabled_by(CAMERA_ENTRY_ID, None)
    await check(ConfigEntryState.SETUP_RETRY, held=False)
    wire._login_script.clear()
    await hass.config_entries.async_reload(CAMERA_ENTRY_ID)
    await check(ConfigEntryState.LOADED, held=True)
    await hass.config_entries.async_unload(CAMERA_ENTRY_ID)
    await check(ConfigEntryState.NOT_LOADED, held=True)
    await hass.config_entries.async_setup(CAMERA_ENTRY_ID)
    await check(ConfigEntryState.LOADED, held=True)
    await hass.config_entries.async_set_disabled_by(
        CAMERA_ENTRY_ID, ConfigEntryDisabler.USER
    )
    await check(ConfigEntryState.NOT_LOADED, held=False)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize(
    "kind", ["unlisted", "ignored", "disabled"], ids=["unlisted", "ignored", "disabled"]
)
@pytest.mark.usefixtures("log_hunt")
async def test_entry_that_holds_nothing_the_hub_lists(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    kind: str,
    kept_id: str | None,
) -> None:
    """Test an entry added that holds no device of the hub.

    An entry for a device the hub does not list, by its MAC address or by
    its identifier, an ignored entry and a disabled one for the camera
    change nothing: the hub entry keeps its coordinators, registry devices
    and entities, and the platforms are told nothing.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    await setup_integration(hass, mock_config_entry)
    runtime = mock_config_entry.runtime_data
    coordinators = dict(runtime.coordinators)
    devices = dr.async_entries_for_config_entry(device_registry, ENTRY_ID)
    entities = er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
    told: list[None] = []
    async_dispatcher_connect(
        hass, SIGNAL_NEW_DEVICE.format(ENTRY_ID), lambda: told.append(None)
    )
    _camera_wire(aioclient_mock, wires, camera).fail_login(
        *[ClientConnectionError()] * 1000
    )
    entry = (
        _camera_entry(camera, "02:00:00:00:99:99", UNLISTED_ID)
        if kind == "unlisted"
        else _camera_entry(camera, device_id=kept_id)
    )
    if kind == "ignored":
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id=CAMERA_ENTRY_ID,
            unique_id=entry.unique_id,
            source=SOURCE_IGNORE,
            data={
                key: value for key, value in entry.data.items() if key == CONF_DEVICE_ID
            },
        )
    elif kind == "disabled":
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id=CAMERA_ENTRY_ID,
            unique_id=entry.unique_id,
            data=dict(entry.data),
            disabled_by=ConfigEntryDisabler.USER,
        )

    await hass.config_entries.async_add(entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert runtime.coordinators == coordinators
    assert dr.async_entries_for_config_entry(device_registry, ENTRY_ID) == devices
    assert er.async_entries_for_config_entry(entity_registry, ENTRY_ID) == entities
    assert not told


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_held_once_its_entry_keeps_its_identifier(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test an entry of the camera that gets the identifier of its device, then another one.

    The hub lists the camera with the MAC address of the hub itself, and
    the loaded entry of the camera knows it by an address and an identifier
    no hub reports: the entry holds nothing until its data gets the
    identifier the camera reports, as the login of a flow stores it. It
    then owns the device of the camera, which the hub entry hands it with
    its id, without a reload, while the entities of the hub entry on it
    wait for that entry to read the camera and the hub keeps a coordinator
    for the camera that relays nothing. The device now carries the key of
    the entry, which keeps it there once the data name a device the hub does
    not list.
    """
    _listed_with_the_hub_mac(fake_device)
    camera = fake_device.children[HUB_CAMERA_ID]
    await setup_integration(hass, mock_config_entry)
    runtime = mock_config_entry.runtime_data
    coordinators = dict(runtime.coordinators)
    camera_entry = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    assert camera_entry is not None
    entities = _camera_entities(entity_registry, camera_entry)
    assert entities
    entry = _camera_entry(camera, UNREPORTED_MAC, UNLISTED_ID)
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)

    async def follow(device_id: str) -> None:
        """Give the entry of the camera an identifier, and let the hub follow it."""
        hass.config_entries.async_update_entry(
            entry, data=entry.data | {CONF_DEVICE_ID: device_id}
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        for _ in range(2):
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    await follow(UNLISTED_ID)
    assert runtime.coordinators == coordinators
    assert device_registry.async_get(camera_entry.id) == camera_entry

    for device_id in (camera.device_id, UNLISTED_ID):
        await follow(device_id)

        assert mock_config_entry.runtime_data is runtime
        assert runtime.coordinators[HUB_CAMERA_ID].held
        moved = device_registry.async_get(camera_entry.id)
        assert (moved.config_entry_id, moved.via_device_id) == (
            CAMERA_ENTRY_ID,
            camera_entry.via_device_id,
        )
        assert _root(entry) in moved.identifiers
        assert _camera_entities(entity_registry, moved).keys() == entities.keys()


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("by_id", [False, True], ids=["mac", "device_id"])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_listed_apart_held_by_its_own_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    by_id: bool,
) -> None:
    """Test a camera the hub lists apart that an entry of its own holds.

    The entry holds the camera by its MAC address, or by its identifier
    while the hub lists it with the MAC address of the hub itself, once it
    connected, and even while its setup fails later: no hub relays a camera
    listed apart. It owns the device of the camera, which keeps its id and
    its link to the hub, and the hub keeps a coordinator for the camera that
    adds back, on that device, the entities of what the hub lists of it, with
    their entity ids. The other camera listed apart stays as it was.
    """
    if by_id:
        _listed_apart_with_the_hub_mac(fake_device)
    await setup_integration(hass, mock_config_entry)
    runtime = mock_config_entry.runtime_data
    garden = device_registry.async_get_device_by_identifier(
        _linked(mock_config_entry, GARDEN_APART), ENTRY_ID
    )
    assert garden is not None
    listed = {
        unique_id: entity.entity_id
        for unique_id, entity in _camera_entities(entity_registry, garden).items()
    }
    assert listed
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        fake_device,
        GARDEN_APART,
        reachable=True,
        by_id=by_id,
        add=False,
    )

    await hass.config_entries.async_add(own.entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert own.entry.state is ConfigEntryState.LOADED
    own.reach(False)
    await hass.config_entries.async_reload(own.entry.entry_id)
    for _ in range(2):
        await advance(hass, freezer)

    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert runtime.coordinators[GARDEN_APART].held
    assert not runtime.coordinators[PORCH_APART].held
    moved = device_registry.async_get(garden.id)
    assert (moved.config_entry_id, moved.via_device_id) == (
        own.entry.entry_id,
        garden.via_device_id,
    )
    assert {
        unique_id: (entity.entity_id, entity.config_entry_id)
        for unique_id, entity in _camera_entities(entity_registry, moved).items()
        if unique_id in listed
    } == {unique_id: (entity_id, ENTRY_ID) for unique_id, entity_id in listed.items()}
    assert [
        (child.info.device_id, child.general) for child in runtime.device.children
    ] == [(GARDEN_APART, True), (PORCH_APART, True)]
    assert device_registry.async_get_device_by_identifier(
        _linked(mock_config_entry, PORCH_APART), ENTRY_ID
    )
    assert not fake_device.relays()


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("by_id", [False, True], ids=["mac", "device_id"])
@pytest.mark.parametrize("refused", [True, False], ids=["refused", "held_back"])
@pytest.mark.usefixtures("log_hunt")
async def test_unlisted_camera_listed_apart_held_by_its_own_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    by_id: bool,
    refused: bool,
) -> None:
    """Test a recorded camera listed apart that an entry of its own holds while the hub does not list it.

    The hub entry set up again finds the list of these cameras refused for
    good, or held back after its reads ran out of time since the setup, so
    that the cameras it listed before are known by their registry devices
    and the record of the entry alone. The camera that an entry of its own
    then holds, by its MAC address or by its identifier, goes into that
    entry with its device as the entry connects, still linked to the hub, and
    stays in the record while that device carries its link to the hub. Both
    cameras keep the entities of what the hub lists of them, until the hub
    lists them again.
    """
    if by_id:
        _listed_apart_with_the_hub_mac(fake_device)
    await setup_integration(hass, mock_config_entry)
    garden, porch = (
        device_registry.async_get_device_by_identifier(
            _linked(mock_config_entry, device_id), ENTRY_ID
        )
        for device_id in (GARDEN_APART, PORCH_APART)
    )
    assert garden is not None
    assert porch is not None
    kept = {
        device.id: _camera_entities(entity_registry, device).keys()
        for device in (garden, porch)
    }
    assert all(kept.values())
    recorded = deepcopy(hass_storage[RECORD]["data"])
    assert recorded["products"].keys() == {GARDEN_APART, PORCH_APART}
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        fake_device,
        GARDEN_APART,
        reachable=True,
        by_id=by_id,
        add=False,
    )
    assert await hass.config_entries.async_unload(ENTRY_ID)
    fake_device.set(
        catalog.GENERAL_CAMERAS.method,
        NO_SUCH_METHOD if refused else _never_answered,
    )
    assert await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    runtime = mock_config_entry.runtime_data
    assert runtime.device.general_refused is refused
    assert [*runtime.coordinators] == [runtime.device.info.device_id]

    await hass.config_entries.async_add(own.entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    moved = device_registry.async_get(garden.id)
    assert (moved.config_entry_id, moved.via_device_id) == (
        own.entry.entry_id,
        garden.via_device_id,
    )
    assert device_registry.async_get(porch.id) is not None
    assert {
        device.id: {
            unique_id
            for unique_id, entity in _camera_entities(entity_registry, device).items()
            if entity.config_entry_id == ENTRY_ID
        }
        for device in (moved, porch)
    } == kept

    await advance(hass, freezer)

    assert hass_storage[RECORD]["data"] == recorded
    assert device_registry.async_get(porch.id) is not None


@pytest.mark.parametrize("fixture_name", ["hub_h200_empty"])
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_listed_apart_given_back_is_recorded_at_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that the record keeps a camera listed apart as an entry of its own takes it and gives it back.

    The hub reads its child list in full and lists a camera apart. An entry
    of its own that holds the camera takes its device, which the hub keeps
    linked to it through a coordinator that relays nothing, and the record
    names the camera under the same key at every step, before any refresh
    of the hub. Once that entry is removed, the hub takes the camera back
    with its device and entities: set up again with its reads of the
    cameras listed apart running out of time, so that the camera has no
    coordinator, the hub entry spares its device as it prunes the registry
    devices its complete child lists miss, among which the device of a
    camera an earlier setup left goes.
    """
    _list_apart(
        fake_device, next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
    )
    await setup_integration(hass, mock_config_entry)
    runtime = mock_config_entry.runtime_data
    recorded = {
        "products": {GARDEN_APART: {"key": GARDEN_KEY, "apart": True}},
        "inherited": [],
    }
    assert hass_storage[RECORD]["data"] == recorded
    garden = runtime.coordinators[GARDEN_APART].async_device_entry()
    assert garden is not None
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        fake_device,
        GARDEN_APART,
        reachable=True,
        by_id=False,
        add=False,
    )

    await hass.config_entries.async_add(own.entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get(garden.id).config_entry_id == own.entry.entry_id
    assert hass_storage[RECORD]["data"] == recorded
    for _ in range(2):
        await advance(hass, freezer)
    assert runtime.coordinators[GARDEN_APART].held
    assert hass_storage[RECORD]["data"] == recorded

    assert await hass.config_entries.async_remove(own.entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get(garden.id).config_entry_id == ENTRY_ID
    assert hass_storage[RECORD]["data"] == recorded
    for _ in range(2):
        await advance(hass, freezer)
    assert not runtime.coordinators[GARDEN_APART].held
    entities = _camera_entities(entity_registry, garden)
    assert entities

    assert await hass.config_entries.async_unload(ENTRY_ID)
    former = _former(hass, mock_config_entry)
    fake_device.set(catalog.GENERAL_CAMERAS.method, _never_answered)
    assert await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    runtime = mock_config_entry.runtime_data
    assert [*runtime.coordinators] == [runtime.device.info.device_id]
    for _ in range(CHILD_REMOVAL_LISTS):
        await advance(hass, freezer)

    assert catalog.GENERAL_CAMERAS.key in runtime.device.backoff
    assert device_registry.async_get(former.id) is None
    assert device_registry.async_get(garden.id) is not None
    assert _camera_entities(entity_registry, garden).keys() == entities.keys()
    await advance(hass, freezer, REGISTRIES_STORED)
    assert hass_storage[RECORD]["data"] == recorded


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("platforms", [[Platform.SENSOR]])
async def test_entity_of_a_value_a_camera_does_not_tell_for_a_while(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a value a camera of the hub does not tell while its hub is set up again.

    A camera tells of its latest alert only once it had one, and the user may
    clear them all: its entity stays in the registry, with what the user made
    of it, and shows a value again once the camera tells one.
    """
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{HUB_CAMERA_KEY}_last_alert"
    )
    assert entity_id is not None
    before, told = entity_registry.async_get(entity_id), hass.states.get(entity_id)
    assert told is not None
    camera = fake_device.children[HUB_CAMERA_ID]
    answer = deepcopy(camera.responses["getLastAlarmInfo"])
    camera.set("getLastAlarmInfo", {"system": {"last_alarm_info": {}}})

    assert await hass.config_entries.async_reload(ENTRY_ID)
    await hass.async_block_till_done(wait_background_tasks=True)
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert entity_registry.async_get(entity_id) == before
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_UNAVAILABLE

    camera.set("getLastAlarmInfo", answer)
    assert await hass.config_entries.async_reload(ENTRY_ID)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get(entity_id) == before
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == told.state


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_listed_apart_kept_whatever_address_it_was_registered_with(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera listed apart keyed by an address another entry is known by.

    The camera is keyed by the MAC address the hub first listed it with,
    which keys its registry device and stays its key once the hub lists it
    with the MAC address of the hub itself. An entry of its own known by
    that first address, under an identifier the hub lists for no device,
    holds the camera by that key: it takes the registry device as it connects,
    with its id and connection, and the hub keeps a coordinator for the camera
    that adds back the entities of what the hub lists of it.
    """
    await setup_integration(hass, mock_config_entry)
    runtime = mock_config_entry.runtime_data
    coordinator = runtime.coordinators[GARDEN_APART]
    garden = coordinator.async_device_entry()
    assert garden is not None
    connection = (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:c2:60")
    assert garden.connections == {connection}
    entities = _camera_entities(entity_registry, garden)
    assert entities
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        fake_device,
        GARDEN_APART,
        reachable=True,
        by_id=False,
        add=False,
    )
    _listed_apart_with_the_hub_mac(fake_device)
    await advance(hass, freezer)
    assert runtime.coordinators[GARDEN_APART] is coordinator
    assert coordinator.device.info.mac == dr.format_mac(fake_device.identity["mac"])

    await hass.config_entries.async_add(own.entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    for _ in range(2):
        await advance(hass, freezer)

    held = runtime.coordinators[GARDEN_APART]
    assert held.held
    assert held.identifier == coordinator.identifier == GARDEN_KEY
    assert (kept := device_registry.async_get(garden.id)) is not None
    assert (kept.config_entry_id, kept.connections) == (
        own.entry.entry_id,
        {connection},
    )
    assert {
        unique_id
        for unique_id, entity in _camera_entities(entity_registry, kept).items()
        if entity.config_entry_id == ENTRY_ID
    } == entities.keys()


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("platforms", [[Platform.SWITCH]])
@pytest.mark.parametrize("by_id", [False, True], ids=["mac", "device_id"])
@pytest.mark.parametrize("answer", [REFUSED, {}], ids=["failed", "without_list"])
@pytest.mark.parametrize("before", [True, False], ids=["before", "after"])
@pytest.mark.usefixtures("log_hunt")
async def test_unlisted_camera_of_the_child_list_held_by_its_own_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    by_id: bool,
    answer: int | JsonObject,
    before: bool,
) -> None:
    """Test a camera of the child list that an entry of its own holds while the hub does not list it.

    The hub entry set up again does not read its child list in full, its
    first page failing or coming without the list, so that the camera it
    relayed to before is known by its registry device alone. An entry of
    its own that holds the camera, by its MAC address or by its identifier
    while the hub lists it with the MAC address of the hub itself, takes
    the device of the camera from the hub entry as it connects, before the
    hub is set up again as after, without waiting for any list. The
    entities of the hub entry stay for it to take over, with their registry
    ids. The device of the sensor paired with the hub, which no other entry
    holds, stays.
    """
    if by_id:
        _listed_with_the_hub_mac(fake_device)
    await setup_integration(hass, mock_config_entry)
    camera_device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    sensor_device = device_registry.async_get_device_by_identifier(
        _linked(mock_config_entry, HUB_SENSOR_ID), ENTRY_ID
    )
    assert camera_device is not None
    assert sensor_device is not None
    kept = {
        entity.id
        for entity in _camera_entities(entity_registry, camera_device).values()
    }
    assert kept
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        fake_device,
        HUB_CAMERA_ID,
        reachable=True,
        by_id=by_id,
        add=False,
    )
    assert await hass.config_entries.async_unload(ENTRY_ID)
    fake_device.set(CHILD_LIST[fake_device.dialect], answer)
    if before:
        await hass.config_entries.async_add(own.entry)

    assert await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    runtime = mock_config_entry.runtime_data
    assert runtime.device.children == ()
    assert [*runtime.coordinators] == [runtime.device.info.device_id]
    assert device_registry.async_get(camera_device.id).config_entry_id == (
        own.entry.entry_id if before else ENTRY_ID
    )
    if not before:
        await hass.config_entries.async_add(own.entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    await advance(hass, freezer, timedelta(minutes=1))

    moved = device_registry.async_get(camera_device.id)
    assert (moved.config_entry_id, moved.via_device_id) == (
        own.entry.entry_id,
        camera_device.via_device_id,
    )
    assert own.entry.state is ConfigEntryState.LOADED
    assert {
        entity.id for entity in _camera_entities(entity_registry, moved).values()
    } >= kept
    assert device_registry.async_get(sensor_device.id) is not None


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("first", [False, True], ids=["twin_last", "twin_first"])
@pytest.mark.usefixtures("log_hunt")
async def test_cameras_listed_with_one_mac_address_registered_apart(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    first: bool,
) -> None:
    """Test two cameras the hub lists with one MAC address, registered for the first time.

    Each camera gets a registry device of its own, linked to the hub. The
    first one in list order is known by the MAC address, with its
    connection; the other only by its link identifier, without connection,
    since the registry would merge the devices of an entry known by the
    same one.
    """
    _relist(fake_device, edit := partial(_with_twin, first=first))
    fake_device._edit(COMPONENT_LIST[fake_device.dialect], COMPONENT_LIST_KEY, edit)
    camera = fake_device.children[HUB_CAMERA_ID]
    fake_device.children[TWIN_ID] = FakeDevice(
        camera.dialect, deepcopy(camera.responses)
    )

    await setup_integration(hass, mock_config_entry)

    hub_entry = device_registry.async_get_device_by_identifier(HUB_DEVICE, ENTRY_ID)
    keyed, linked = (TWIN, HUB_CAMERA) if first else (HUB_CAMERA, TWIN)
    assert [
        (device_entry.identifiers, device_entry.connections, device_entry.via_device_id)
        for device_entry in (
            device_registry.async_get_device_by_identifier(identifier, ENTRY_ID)
            for identifier in (keyed, linked)
        )
    ] == [
        (
            {(DOMAIN, HUB_CAMERA_KEY), keyed},
            {_camera_connection(camera)},
            hub_entry.id,
        ),
        ({linked}, set(), hub_entry.id),
    ]


# Identifier of a second camera that the hub of the camera family lists with
# the MAC address of its first one, and the identifier of its registry device.
TWIN_ID: Final = "7E1C" * 10
TWIN: Final = (DOMAIN, link_identifier(HUB_KEY, TWIN_ID))


def _with_twin(entries: list[JsonObject], *, first: bool = False) -> list[JsonObject]:
    """Return the entries of a list of the hub, the first camera listed twice.

    The second entry stands for the second camera, which only differs from
    the first by its identifier, listed after the other devices, or before
    them when asked.
    """
    twin = next(entry for entry in entries if entry["device_id"] == HUB_CAMERA_ID) | {
        "device_id": TWIN_ID
    }
    return [twin, *entries] if first else [*entries, twin]


def _listed_as(*device_ids: str) -> Callable[[list[JsonObject]], list[JsonObject]]:
    """Return what makes a list of the hub hold its camera under identifiers.

    The camera comes first, once for each identifier, in their order.
    """

    def edit(entries: list[JsonObject]) -> list[JsonObject]:
        """Return the entries of a list, the camera under the identifiers given."""
        names = {HUB_CAMERA_ID, TWIN_ID}
        camera = next(entry for entry in entries if entry["device_id"] in names)
        return [
            *(camera | {"device_id": device_id} for device_id in device_ids),
            *(entry for entry in entries if entry["device_id"] not in names),
        ]

    return edit


def _named_twice(fake_device: FakeDevice) -> None:
    """Let the hub answer for its camera under either of two identifiers."""
    camera = fake_device.children[HUB_CAMERA_ID]
    fake_device.children[TWIN_ID] = FakeDevice(
        camera.dialect, deepcopy(camera.responses)
    )
    fake_device._edit(
        COMPONENT_LIST[fake_device.dialect],
        COMPONENT_LIST_KEY,
        _listed_as(HUB_CAMERA_ID, TWIN_ID),
    )


async def _set_up_listed_twice(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> dr.DeviceEntry:
    """Set up the hub listing one camera under two identifiers.

    The registry device an earlier setup left carries both, which tells that
    they are one camera. Return that device once the entry is set up.
    """
    _named_twice(fake_device)
    _relist(fake_device, _listed_as(HUB_CAMERA_ID, TWIN_ID))
    entry.add_to_hass(hass)
    shared = device_registry.async_get_or_create(
        config_entry_id=ENTRY_ID,
        identifiers=(names := {(DOMAIN, HUB_CAMERA_KEY), HUB_CAMERA, TWIN}),
        connections={_camera_connection(fake_device.children[HUB_CAMERA_ID])},
    )
    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    coordinators = entry.runtime_data.coordinators
    assert [*coordinators][1:] == [HUB_CAMERA_ID, HUB_SENSOR_ID]
    device_entry = coordinators[HUB_CAMERA_ID].async_device_entry()
    assert device_entry is not None
    assert (device_entry.id, device_entry.identifiers) == (shared.id, names)
    return device_entry


def _device_entities(
    entity_registry: er.EntityRegistry, device_id: str
) -> dict[str, str]:
    """Return the unique ids of the registered entities of a registry device."""
    return {
        entity.entity_id: entity.unique_id
        for entity in er.async_entries_for_device(
            entity_registry, device_id, include_disabled_entities=True
        )
    }


def _of(entities: dict[str, str], key: str) -> set[str]:
    """Return the entities whose unique ids are those of a product key."""
    return {
        entity_id
        for entity_id, unique_id in entities.items()
        if unique_id.startswith(f"{key}_")
    }


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("left", [HUB_CAMERA_ID, TWIN_ID], ids=["first", "second"])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_listed_under_two_identifiers_shown_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    left: str,
) -> None:
    """Test a camera listed under two identifiers that its registry device carries.

    The first identifier shows the camera and the other one waits, without
    a coordinator, so that no entity comes twice. Whichever leaves the list,
    the camera keeps its key, its registry device linked to the hub, and its
    entities, available.
    """
    device_entry = await _set_up_listed_twice(
        hass, device_registry, mock_config_entry, fake_device
    )
    coordinators = mock_config_entry.runtime_data.coordinators
    entities = _device_entities(entity_registry, device_entry.id)
    assert entities
    assert _of(entities, HUB_CAMERA_KEY) == set(entities)

    _relist(fake_device, _without(left))
    for _ in range(CHILD_REMOVAL_LISTS + 1):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    (shown,) = {HUB_CAMERA_ID, TWIN_ID} - {left}
    assert left not in coordinators
    assert coordinators[shown].identifier == HUB_CAMERA_KEY
    kept = attrgetter("config_entry_id", "identifiers", "connections", "via_device_id")
    assert kept(device_registry.async_get(device_entry.id)) == kept(device_entry)
    assert _device_entities(entity_registry, device_entry.id) == entities
    assert _available(hass, set(entities))


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize(
    "first", [(HUB_CAMERA_ID,), (HUB_CAMERA_ID, TWIN_ID)], ids=["once", "twice"]
)
@pytest.mark.parametrize(
    "listed",
    [(HUB_CAMERA_ID, TWIN_ID), (TWIN_ID, HUB_CAMERA_ID)],
    ids=["in_order", "reversed"],
)
@pytest.mark.usefixtures("log_hunt")
async def test_camera_its_own_entry_knows_under_the_second_of_two_identifiers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    first: tuple[str, ...],
    listed: tuple[str, str],
) -> None:
    """Test a camera listed under two identifiers, the second of which its entry stores.

    That entry, which the user disabled, has the address the hub lists both
    with, so that the two are one camera from the first list on: one
    coordinator shows it at every step, reloads included, on one registry
    device, with the same entities, available, and no value comes twice.
    Once the hub lists the second identifier alone, that one shows it.
    """
    _named_twice(fake_device)
    camera_entry = _camera_entry(
        fake_device.children[HUB_CAMERA_ID], mac=HUB_CAMERA_KEY, device_id=TWIN_ID
    )
    camera_entry.add_to_hass(hass)
    await hass.config_entries.async_set_disabled_by(
        camera_entry.entry_id, ConfigEntryDisabler.USER
    )
    _relist(fake_device, _listed_as(*first))
    await setup_integration(hass, mock_config_entry)
    (device,) = device_registry.async_get_devices(
        identifiers={(DOMAIN, HUB_CAMERA_KEY)}
    )
    entities = _device_entities(entity_registry, device.id)
    assert entities

    for reload, *names in (
        (False, *listed),
        (True, *listed),
        (False, TWIN_ID),
        (True, TWIN_ID),
    ):
        _relist(fake_device, _listed_as(*names))
        if reload:
            await hass.config_entries.async_reload(ENTRY_ID)
            await hass.async_block_till_done(wait_background_tasks=True)
        for _ in range(CHILD_REMOVAL_LISTS + 1):
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        (shown,) = {HUB_CAMERA_ID, TWIN_ID} & (
            mock_config_entry.runtime_data.coordinators.keys()
        )
        assert shown in names
        assert device_registry.async_get_devices(identifiers={HUB_CAMERA, TWIN}) == [
            device_registry.async_get(device.id)
        ]
        assert _device_entities(entity_registry, device.id) == entities
        assert _available(hass, set(entities))


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_paired_again_while_home_assistant_was_stopped(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a camera the hub lists under another identifier at the next start.

    The record and the registry device know the camera by the identifier it
    was paired under before. The setup finds both by its MAC address, adds the
    link of the new identifier to the device, which never loses one, and takes
    over its entity, and the lists that miss the earlier identifier let
    nothing go: the camera keeps its entities, available.
    """
    mock_config_entry.add_to_hass(hass)
    hass_storage[RECORD] = _stored({TWIN_ID: (HUB_CAMERA_KEY, False)})
    former = _former(hass, mock_config_entry, TWIN_ID, HUB_CAMERA_KEY)
    led = entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"{HUB_CAMERA_KEY}_led",
        config_entry=mock_config_entry,
        device_id=former.id,
    )

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    identifiers = {TWIN, HUB_CAMERA, (DOMAIN, HUB_CAMERA_KEY)}
    assert device_registry.async_get(former.id).identifiers == identifiers
    kept = _device_entities(entity_registry, former.id)
    assert _of(kept, HUB_CAMERA_KEY) == set(kept)
    assert entity_registry.async_get(led.entity_id).id == led.id
    for _ in range(CHILD_REMOVAL_LISTS):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    device = device_registry.async_get(former.id)
    assert (device.identifiers, device.via_device_id) == (
        identifiers,
        former.via_device_id,
    )
    assert _device_entities(entity_registry, former.id) == kept
    assert _available(hass, set(kept))


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_listed_under_two_identifiers_removed_once_none_listed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the deletion by hand of a camera the hub lists under two identifiers.

    It is refused while the hub lists the identifier that shows the camera,
    even once the latest complete list misses the other one, and lets the
    camera go once the hub lists neither: the identifier that waited, which
    the client still keeps, does not bring it back.
    """
    device_entry = await _set_up_listed_twice(
        hass, device_registry, mock_config_entry, fake_device
    )
    coordinators = mock_config_entry.runtime_data.coordinators
    root_id = next(iter(coordinators))

    for listed in ((HUB_CAMERA_ID, TWIN_ID), (HUB_CAMERA_ID,)):
        _relist(fake_device, _listed_as(*listed))
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        refusal = await _async_refused_removal(hass, mock_config_entry, device_entry)
        assert refusal.translation_key == "remove_paired_camera"

    _relist(fake_device, _without(HUB_CAMERA_ID))
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert await async_remove_config_entry_device(hass, mock_config_entry, device_entry)
    device_registry.async_remove_device(device_entry.id)
    for _ in range(CHILD_REMOVAL_LISTS + 1):
        assert [*coordinators] == [root_id, HUB_SENSOR_ID]
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert not device_registry.async_get_devices(identifiers={HUB_CAMERA, TWIN})


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("log_hunt")
async def test_camera_removed_by_hand_as_the_hub_lets_it_go(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the deletion by hand of a camera that a refresh of its hub overtakes.

    The hub lists the camera no more and the client still keeps it. While
    the camera the deletion lets go leaves its media session, the complete
    list that misses it once too often lets it go, which takes its registry
    device off the hub and keeps it. The deletion then goes through, and the
    session is left once.
    """
    await setup_integration(hass, mock_config_entry)
    coordinators = mock_config_entry.runtime_data.coordinators
    device_entry = coordinators[HUB_CAMERA_ID].async_device_entry()
    assert device_entry is not None
    order = [*coordinators]
    _relist(fake_device, _without(HUB_CAMERA_ID))
    for _ in range(CHILD_REMOVAL_LISTS - 1):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert [*coordinators] == order
    media = coordinators[HUB_CAMERA_ID].media
    leave = media.async_forget
    left: list[str] = []
    reached, released = hass.loop.create_future(), hass.loop.create_future()

    async def held_back(device_id: str) -> None:
        """Leave the session of a device once the test lets it."""
        left.append(device_id)
        reached.set_result(None)
        await released
        await leave(device_id)

    with patch.object(media, "async_forget", held_back):
        # Home Assistant does not track the task of the removal, so that the
        # refresh of the hub is waited for while the removal is held back.
        removal = hass.loop.create_task(
            async_remove_config_entry_device(hass, mock_config_entry, device_entry)
        )
        await reached
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        assert [*coordinators] == [order[0], HUB_SENSOR_ID]
        assert device_registry.async_get(device_entry.id).via_device_id is None
        released.set_result(None)
        assert await removal
        await hass.async_block_till_done(wait_background_tasks=True)

    assert left == [HUB_CAMERA_ID]
    assert [*coordinators] == [order[0], HUB_SENSOR_ID]


def test_entry_without_unique_id_has_no_key() -> None:
    """Test that an entry without unique id fails loudly when its key is asked."""
    with pytest.raises(ConfigEntryError) as raised:
        entry_key(MockConfigEntry(domain=DOMAIN, unique_id=None))

    assert raised.value.translation_key == "missing_unique_id"


# Identifiers of a product a placement looks up, and the MAC address it is
# known by, all synthetic.
PRODUCT: Final = (DOMAIN, "02:00:00:00:53:20")
PRODUCT_LINK: Final = (DOMAIN, "02:00:00:00:53:21_5E7E")
PRODUCT_CONNECTION: Final = (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:53:20")


def _other_entry(hass: HomeAssistant, **kwargs: Any) -> MockConfigEntry:
    """Add another config entry, of the integration unless told, reached directly."""
    entry = MockConfigEntry(
        **{
            "domain": DOMAIN,
            "entry_id": CAMERA_ENTRY_ID,
            "unique_id": "02:00:00:00:53:30",
            "title": "Garden camera",
        }
        | kwargs
    )
    entry.add_to_hass(hass)
    return entry


async def test_place_device_warns_once_about_duplicates(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a product two registry devices stand for, which a placement warns about once.

    The device the entry owns is the one placed, although the other one is
    the older, and the warning tells neither identifier.
    """
    mock_config_entry.add_to_hass(hass)
    _other_entry(hass)
    device_registry.async_get_or_create(
        config_entry_id=CAMERA_ENTRY_ID, identifiers={PRODUCT_LINK}
    )
    own = device_registry.async_get_or_create(
        config_entry_id=ENTRY_ID, identifiers={PRODUCT}
    )

    for _ in range(2):
        placed = async_place_device(
            hass,
            ENTRY_ID,
            identifiers={PRODUCT, PRODUCT_LINK},
            connections=set(),
            name="Garden camera",
        )
        assert placed.id == own.id

    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
    ]
    assert warnings == [
        f"{mock_config_entry.title} has 2 devices in Home Assistant, "
        f"{mock_config_entry.title} keeps the one it owns: the others can be deleted"
    ]


@pytest.mark.parametrize("refused", [False, True], ids=["fallback", "found"])
async def test_place_device_refused_by_a_device_known_the_same_way(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    refused: bool,
) -> None:
    """Test a move Home Assistant refuses, the target holding a device known the same way.

    The placement warns once and gives the device of the target, or the
    device found as it is when the target cannot give one either. The entity
    of the other entry is back on the device that did not move.
    """
    mock_config_entry.add_to_hass(hass)
    other = _other_entry(hass)
    found = device_registry.async_get_or_create(
        config_entry_id=CAMERA_ENTRY_ID, identifiers={PRODUCT}
    )
    kept = entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"{PRODUCT[1]}_led",
        config_entry=other,
        device_id=found.id,
    )
    held = device_registry.async_get_or_create(
        config_entry_id=ENTRY_ID, connections={PRODUCT_CONNECTION}
    )

    with patch.object(
        dr.DeviceRegistry,
        "async_get_or_create_from_info",
        side_effect=dr.DeviceInfoError(DOMAIN, {}, "refused") if refused else None,
        autospec=True,
        wraps=None if refused else dr.DeviceRegistry.async_get_or_create_from_info,
    ):
        placed = async_place_device(
            hass,
            ENTRY_ID,
            identifiers={PRODUCT},
            connections={PRODUCT_CONNECTION},
            name="Garden camera",
        )

    left = entity_registry.async_get(kept.entity_id)
    assert (left.id, left.device_id) == (kept.id, found.id)
    assert placed.id == (found.id if refused else held.id)
    assert device_registry.async_get(found.id).config_entry_id == CAMERA_ENTRY_ID
    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
    ] == [
        f"Could not move Garden camera to {mock_config_entry.title}, which already "
        "has a device known the same way: delete the one no longer used"
    ]


async def test_move_out_of_a_disabled_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the move of a device its disabled entry keeps disabled into an enabled one.

    Every entity stays on the device with its entry: those of the enabled
    entry the device kept disabled are enabled, which reloads nothing, one
    the user disabled stays so, and those of the disabled entry are disabled
    with it.
    """
    mock_config_entry.add_to_hass(hass)
    _other_entry(hass, disabled_by=ConfigEntryDisabler.USER)
    device = device_registry.async_get_or_create(
        config_entry_id=CAMERA_ENTRY_ID,
        identifiers={PRODUCT},
        disabled_by=dr.DeviceEntryDisabler.CONFIG_ENTRY,
    )
    before = {
        key: entity_registry.async_get_or_create(
            SWITCH_DOMAIN,
            DOMAIN,
            f"{PRODUCT[1]}_{key}",
            config_entry=hass.config_entries.async_get_entry(entry_id),
            device_id=device.id,
            disabled_by=disabled_by,
        )
        for key, entry_id, disabled_by in (
            ("led", ENTRY_ID, er.RegistryEntryDisabler.DEVICE),
            ("privacy", ENTRY_ID, er.RegistryEntryDisabler.USER),
            ("flip", CAMERA_ENTRY_ID, er.RegistryEntryDisabler.CONFIG_ENTRY),
        )
    }
    assert {key: entity.disabled_by for key, entity in before.items()} == {
        "led": er.RegistryEntryDisabler.DEVICE,
        "privacy": er.RegistryEntryDisabler.USER,
        "flip": er.RegistryEntryDisabler.CONFIG_ENTRY,
    }

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        moved = async_apply_placement(
            hass, device, {"new_config_entry_id": mock_config_entry.entry_id}
        )
        await advance(hass, freezer, timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1))

    reload.assert_not_called()
    assert (moved.id, moved.config_entry_id, moved.disabled_by) == (
        device.id,
        ENTRY_ID,
        None,
    )
    after = {
        key: entity_registry.async_get(entity.entity_id)
        for key, entity in before.items()
    }
    assert {
        key: (entity.id, entity.config_entry_id, entity.device_id)
        for key, entity in after.items()
    } == {
        key: (entity.id, entity.config_entry_id, device.id)
        for key, entity in before.items()
    }
    assert {key: entity.disabled_by for key, entity in after.items()} == {
        "led": None,
        "privacy": er.RegistryEntryDisabler.USER,
        "flip": er.RegistryEntryDisabler.CONFIG_ENTRY,
    }


async def test_product_names(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the names of a product: its keys, and those its device carries if any."""
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=ENTRY_ID,
        identifiers={(DOMAIN, "5E7E"), ("guest", "5E7F")},
    )
    assert product_names(device, "5E80") == {"5E7E", "5E80"}
    assert product_names(None, "5E80", "5E81") == {"5E80", "5E81"}


@pytest.mark.parametrize(
    ("identifiers", "listed"),
    [
        pytest.param({PRODUCT, PRODUCT_LINK}, True, id="linked"),
        pytest.param({PRODUCT}, False, id="never_linked"),
        pytest.param({("guest", PRODUCT_LINK[1])}, False, id="another_integration"),
    ],
)
async def test_listed_under(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    identifiers: set[tuple[str, str]],
    listed: bool,
) -> None:
    """Test which devices carry the identifier a hub links a product by.

    Home Assistant does not know that hub, and an identifier of another
    integration says nothing of one.
    """
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=ENTRY_ID, identifiers=identifiers
    )
    assert listed_under(device, "5E7E") is listed
    assert not listed_under(device, "5E7F")


@pytest.mark.parametrize(
    ("listed", "value", "given"),
    [
        pytest.param({}, "led", True, id="unrecorded"),
        pytest.param({"5E7E": False}, "led", True, id="relayed"),
        pytest.param({"5E7E": True}, "led", False, id="listed_apart"),
        pytest.param({"5E7E": True}, "backup_wifi", True, id="listed_apart_by_both"),
        pytest.param({"5E7E": True, "5E7F": False}, "led", False, id="another_relayed"),
        pytest.param({"5E7E": True, "5E80": False}, "led", True, id="in_both_lists"),
    ],
)
async def test_entities_of_a_removed_entry_a_hub_inherits(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    listed: dict[str, bool],
    value: str,
    given: bool,
) -> None:
    """Test which entities of a product a hub gets, as its record tells it lists it.

    It gets those built on any name of the product, unless it only lists the
    product apart from its child list, under every identifier the device
    carries, and none of them is one such a list feeds.
    """
    mock_config_entry.add_to_hass(hass)
    own = _other_entry(hass)
    link = (DOMAIN, link_identifier(entry_key(mock_config_entry), "5E80"))
    device = device_registry.async_get_or_create(
        config_entry_id=ENTRY_ID, identifiers={PRODUCT, PRODUCT_LINK, link}
    )
    entities = [
        entity_registry.async_get_or_create(
            SWITCH_DOMAIN,
            DOMAIN,
            f"{name}_{value}",
            config_entry=own,
            device_id=device.id,
        ).entity_id
        for _, name in (PRODUCT, PRODUCT_LINK, link)
    ]
    record = TapoKasaRecord(hass, mock_config_entry, mock_config_entry.title)
    record.products = {
        device_id: TapoKasaProductRecord(key=f"key of {device_id}", apart=apart)
        for device_id, apart in listed.items()
    }

    async_inherit(hass, device, own.entry_id, record)

    assert {
        entity_registry.async_get(entity_id).config_entry_id for entity_id in entities
    } == {ENTRY_ID if given else own.entry_id}
    assert record.inherited == (
        {name for _, name in (PRODUCT, PRODUCT_LINK, link)} if given else set()
    )


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
async def test_record_lost(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a camera keeps the key its device carries once the record is lost.

    The hub lists an address for the camera it knows by its link identifier,
    which would be its key if it were new.
    """
    link = link_identifier(entry_key(mock_config_entry), PORCH_APART)
    hass_storage[RECORD] = _stored({PORCH_APART: (link, True)})
    await setup_integration(hass, mock_config_entry)
    devices = {
        device.id: device.identifiers
        for device in dr.async_entries_for_config_entry(device_registry, ENTRY_ID)
    }
    assert await hass.config_entries.async_unload(ENTRY_ID)
    del hass_storage[RECORD]

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()

    coordinators = mock_config_entry.runtime_data.coordinators
    assert coordinators[PORCH_APART].identifier == link
    assert coordinators[GARDEN_APART].identifier == GARDEN_KEY
    assert {
        device.id: device.identifiers
        for device in dr.async_entries_for_config_entry(device_registry, ENTRY_ID)
    } == devices


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
async def test_recorded_key_kept_from_the_first_listed(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test two cameras listed with one address, recorded as the key of the second.

    The first one of the list, which the record does not know, is another
    camera: it takes its link identifier, and a device of its own.
    """
    hass_storage[RECORD] = _stored({PORCH_APART: (GARDEN_KEY, True)})
    _relist_apart(
        fake_device,
        lambda entries: [entry | {"mac": entries[0]["mac"]} for entry in entries],
    )
    await setup_integration(hass, mock_config_entry)

    coordinators = mock_config_entry.runtime_data.coordinators
    assert coordinators[PORCH_APART].identifier == GARDEN_KEY
    assert coordinators[GARDEN_APART].identifier == link_identifier(
        entry_key(mock_config_entry), GARDEN_APART
    )
    assert len(
        {coordinator.async_device_entry().id for coordinator in coordinators.values()}
    ) == len(coordinators)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_record_unreadable(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a record of the hub Home Assistant cannot read, then can again.

    The setup waits, with a translated reason, instead of giving the camera
    of the hub another key, and a later one takes the key recorded.
    """
    link = HUB_CAMERA[1]
    hass_storage[RECORD] = _stored({HUB_CAMERA_ID: (link, False)})
    load = Store.async_load

    async def failing(store: Store[Any]) -> Any:
        """Read a file, except the one of the record."""
        if store.key == RECORD:
            raise HomeAssistantError("Error while loading") from PermissionError()
        return await load(store)

    with patch.object(Store, "async_load", failing):
        await setup_integration(hass, mock_config_entry)
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert mock_config_entry.error_reason_translation_key == "record_unreadable"

    await hass.config_entries.async_reload(ENTRY_ID)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    coordinators = mock_config_entry.runtime_data.coordinators
    assert coordinators[HUB_CAMERA_ID].identifier == link


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_record_of_a_later_version(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a record of the hub in a later version of its format, left as it is.

    The setup waits, with a translated reason, for a record it can read.
    """
    stored = _stored({HUB_CAMERA_ID: (HUB_CAMERA_KEY, False)}) | {
        "version": RECORD_VERSION + 1
    }
    hass_storage[RECORD] = deepcopy(stored)

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "record_unreadable"
    assert hass_storage[RECORD] == stored


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_own_entry_beside_an_unreadable_record(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the own entry of a camera whose hub waits for a record it cannot read.

    The entry never reads that record: it is set up, and takes the device the
    hub had, while the hub waits. The hub links the device it no longer holds
    once its record can be read.
    """
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    assert await hass.config_entries.async_unload(ENTRY_ID)
    load = Store.async_load

    async def failing(store: Store[Any]) -> Any:
        """Read a file, except the one of the record."""
        if store.key == RECORD:
            raise HomeAssistantError("Error while loading") from PermissionError()
        return await load(store)

    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, HUB_CAMERA_ID, reachable=True, by_id=False
    )
    with patch.object(Store, "async_load", failing):
        assert not await hass.config_entries.async_setup(ENTRY_ID)
        assert await hass.config_entries.async_setup(own.entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.error_reason_translation_key == "record_unreadable"
    assert own.entry.state is ConfigEntryState.LOADED
    held = device_registry.async_get(device.id)
    assert held.config_entry_id == own.entry.entry_id

    await hass.config_entries.async_reload(ENTRY_ID)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    held = device_registry.async_get(device.id)
    assert held.config_entry_id == own.entry.entry_id
    hub = device_registry.async_get_device_by_identifier((DOMAIN, HUB_KEY), ENTRY_ID)
    assert held.via_device_id == hub.id


@pytest.mark.parametrize("disabled_by", [None, ConfigEntryDisabler.USER])
@pytest.mark.parametrize("state", ConfigEntryState)
async def test_hub_shows_what_it_links_while_its_setup_runs(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    state: ConfigEntryState,
    disabled_by: ConfigEntryDisabler | None,
) -> None:
    """Test a hub that has not relayed in its current setup, in each state of its entry.

    It shows what it links while Home Assistant holds its setup lock, as in
    a setup, an unload or a reload, but for one whose setup or unload failed,
    or that the user disables meanwhile, which relays nothing.
    """
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_set_disabled_by(ENTRY_ID, disabled_by)
    mock_config_entry.mock_state(hass, state)
    assert not async_shows(hass, mock_config_entry, HUB_CAMERA_ID)

    async with mock_config_entry.setup_lock:
        assert async_shows(hass, mock_config_entry, HUB_CAMERA_ID) is (
            disabled_by is None
            and state
            in {
                ConfigEntryState.NOT_LOADED,
                ConfigEntryState.SETUP_IN_PROGRESS,
                ConfigEntryState.LOADED,
                ConfigEntryState.UNLOAD_IN_PROGRESS,
            }
        )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_listing_hub_of_a_camera_out_of_reach(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a hub that lists a camera out of reach.

    The hub still lists the camera, so it is still found as the hub that
    lists it. It keeps relaying for the camera while it owns its device,
    since its loss of reach gives the camera back to no one, and does not
    once the entry of the camera owns it.
    """
    await setup_integration(hass, mock_config_entry)
    camera_entry = _camera_entry(fake_device.children[HUB_CAMERA_ID])
    camera_entry.add_to_hass(hass)
    assert async_listing_hub(hass, device_id=HUB_CAMERA_ID, relayed=True) is (
        mock_config_entry
    )

    fake_device.offline(HUB_CAMERA_ID)
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert async_listing_hub(hass, device_id=HUB_CAMERA_ID, relayed=True) is (
        mock_config_entry
    )

    _give_to_its_entry(device_registry)

    assert async_listing_hub(hass, device_id=HUB_CAMERA_ID) is mock_config_entry
    assert async_listing_hub(hass, device_id=HUB_CAMERA_ID, relayed=True) is None


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_reached_directly_reloads_once_while_relayed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera reached directly that stops answering while the hub relays it.

    Its entry is reloaded once for failures in a row, so that its setup
    waits while the hub shows the camera, but neither while it installs a
    firmware, which restarts the camera, nor before the entry is loaded,
    since Home Assistant then tries its setup again by itself.
    """
    await setup_integration(hass, mock_config_entry)
    await _set_up_camera_entry(
        hass, aioclient_mock, wires, fake_device.children[HUB_CAMERA_ID]
    )
    camera_entry = hass.config_entries.async_get_known_entry(CAMERA_ENTRY_ID)
    runtime = camera_entry.runtime_data
    root = runtime.coordinators[runtime.device.info.device_id]

    with patch.object(root, "async_schedule_reload") as reload:
        with patch.object(root, "installing", True):
            root.async_handle_failure(TapoKasaConnectionError())
        camera_entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
        root.async_handle_failure(TapoKasaConnectionError())
        camera_entry.mock_state(hass, ConfigEntryState.LOADED)
        reload.assert_not_called()
        for _ in range(2):
            root.async_handle_failure(TapoKasaConnectionError())

    reload.assert_called_once_with("a hub relays it")


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_hub_disabled_while_it_relays_places_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a hub whose entry is being disabled while it refreshes.

    The relay places, detaches and records nothing: a camera the hub no
    longer lists keeps its link, and no registry event comes.
    """
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    events = async_capture_events(hass, dr.EVENT_DEVICE_REGISTRY_UPDATED)
    _relist(fake_device, _without(HUB_CAMERA_ID))
    mock_config_entry.disabled_by = ConfigEntryDisabler.USER

    for _ in range(CHILD_REMOVAL_LISTS + 1):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert events == []
    assert device_registry.async_get(device.id) == device
    assert HUB_CAMERA_ID in mock_config_entry.runtime_data.coordinators
    mock_config_entry.disabled_by = None


# Config entry, address and MAC address of a second hub of the model of the
# hub, which lists the devices of the hub with the same MAC addresses.
SECOND_HUB_ENTRY_ID: Final = "01KTAPOKASATESTENTRY000003"
SECOND_HUB_HOST: Final = "192.0.2.45"
SECOND_HUB_MAC: Final = "02-00-00-00-53-45"


async def _set_up_second_hub(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fake_device: FakeDevice,
    *listed_apart: JsonObject,
) -> MockConfigEntry:
    """Set up a second hub that lists the devices of the hub, at its own address.

    Given cameras to list apart, it lists them in place of the camera of the
    hub.
    """
    second = FakeDevice.from_content(
        loads(
            dumps(fixture_content(HUB_FIXTURE)).replace(
                dumps(identity(fake_device)["mac"]), dumps(SECOND_HUB_MAC)
            )
        )
    )
    if listed_apart:
        _relist(second, _without(HUB_CAMERA_ID))
        _list_apart(second, *listed_apart)
    wire_of(aioclient_mock, second, encryption_of(second), SECOND_HUB_HOST)
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=SECOND_HUB_ENTRY_ID,
        unique_id=mac_identifier(SECOND_HUB_MAC),
        title="Attic hub",
        data=entry_data(second, encryption_of(second), host=SECOND_HUB_HOST),
    )
    await setup_integration(hass, entry)
    return entry


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_two_hubs_list(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera two hubs list with its MAC address, which one hub links.

    The hub set up first gives the camera its coordinator and links its
    registry device, which the other leaves to it. Once the first hub no
    longer reads its child list in full, the other hub shows the camera
    alone and takes the link at once, without a coordinator; the first hub
    then lets its coordinator go, and the other gives the camera a
    coordinator under the same key, on the same registry device, with the
    same entities, none of which left the registry meanwhile. Which hub reads
    its lists first decides how many refreshes that takes, four at most.
    """
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    second = await _set_up_second_hub(hass, aioclient_mock, fake_device)
    second_root = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry_key(second)), SECOND_HUB_ENTRY_ID
    )
    assert HUB_CAMERA_ID not in second.runtime_data.coordinators
    assert device_registry.async_get(device.id).via_device_id == device.via_device_id
    assert "Leaving Garden camera to another hub, which already shows it" in (
        caplog.text
    )

    entities = {
        entity.entity_id: entity.id
        for entity in er.async_entries_for_device(
            entity_registry, device.id, include_disabled_entities=True
        )
    }
    changes = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)
    fake_device.missing.add(CHILD_LIST[fake_device.dialect])
    for _ in range(4):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert "Showing Garden camera, which no other hub shows any more" in caplog.text
    assert HUB_CAMERA_ID not in mock_config_entry.runtime_data.coordinators
    coordinator = second.runtime_data.coordinators[HUB_CAMERA_ID]
    assert coordinator.identifier == HUB_CAMERA_KEY
    assert coordinator.device_id == device.id
    assert device_registry.async_get(device.id).via_device_id == second_root.id
    assert {change.data["action"] for change in changes} == {"update"}
    assert {
        entity.entity_id: entity.id
        for entity in er.async_entries_for_config_entry(
            entity_registry, SECOND_HUB_ENTRY_ID
        )
        if entity.device_id == device.id
    } == entities
    assert all(
        hass.states.get(entity_id) is not None
        for entity_id in entities
        if not entity_registry.async_get(entity_id).disabled
    )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_paired_again_waits_for_its_earlier_listing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera the hub lists again under a new identifier, then the first.

    While the client keeps the earlier identifier, the new one waits,
    without a coordinator, which is logged once: two coordinators never
    share a key, even once the registry device carries both identifiers.
    Once the client dropped the earlier one, the camera inherits its key,
    its registry device and its entities, and takes its place in the record.
    """
    await setup_integration(hass, mock_config_entry)
    coordinators = mock_config_entry.runtime_data.coordinators
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    entities = _device_entities(entity_registry, device.id)
    camera = fake_device.children[HUB_CAMERA_ID]
    fake_device.children[TWIN_ID] = FakeDevice(
        camera.dialect, deepcopy(camera.responses)
    )
    for earlier, later in (HUB_CAMERA_ID, TWIN_ID), (TWIN_ID, HUB_CAMERA_ID):
        caplog.clear()
        paired_again = _identified(earlier, later)
        _relist(fake_device, paired_again)
        fake_device._edit(
            COMPONENT_LIST[fake_device.dialect], COMPONENT_LIST_KEY, paired_again
        )
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        assert later not in coordinators
        for _ in range(CHILD_REMOVAL_LISTS + 1):
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)
            assert len({known.identifier for known in coordinators.values()}) == len(
                coordinators
            )

        waiting = "again once Hallway hub drops its earlier listing"
        assert caplog.text.count(waiting) == 1
        assert "does not generate unique IDs" not in caplog.text
        assert earlier not in coordinators
        assert coordinators[later].identifier == HUB_CAMERA_KEY
        assert coordinators[later].device_id == device.id
        assert _device_entities(entity_registry, device.id) == entities
        assert STATE_UNAVAILABLE not in {
            state.state for state in map(hass.states.get, entities) if state is not None
        }
        await advance(hass, freezer, REGISTRIES_STORED)
        assert hass_storage[RECORD]["data"] == {
            "products": {later: {"key": HUB_CAMERA_KEY, "apart": False}},
            "inherited": [],
        }


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize(
    "history",
    [
        [(1, HUB_CAMERA_ID), (CHILD_REMOVAL_LISTS + 1, TWIN_ID)],
        [(2, HUB_CAMERA_ID), (CHILD_REMOVAL_LISTS + 1, TWIN_ID)],
        [(3, TWIN_ID, HUB_CAMERA_ID), (CHILD_REMOVAL_LISTS + 1, TWIN_ID)],
        [(3, TWIN_ID, HUB_CAMERA_ID), (CHILD_REMOVAL_LISTS + 1, HUB_CAMERA_ID)],
        [(3, HUB_CAMERA_ID, TWIN_ID), (CHILD_REMOVAL_LISTS + 1, HUB_CAMERA_ID)],
    ],
    ids=["once", "twice", "beside", "beside_then_alone", "ahead_then_alone"],
)
@pytest.mark.usefixtures("log_hunt")
async def test_camera_paired_again_whose_earlier_identifier_comes_back(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    registry_events: list[Event[dr.EventDeviceRegistryUpdatedData]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    history: list[tuple[int, *tuple[str, ...]]],
) -> None:
    """Test a camera paired again whose hub lists its earlier identifier once more.

    The camera inherited its key and its registry device under its new
    identifier, and the earlier one is listed again, in its place for a few
    lists or beside it: the device carries both, so they are one camera. At
    every step one coordinator at most shows it, on its registry device, and
    in the end its entities are those it had, available, under its key. The
    identifier that waited leaves without a trace: the hub neither unlinks
    the camera it still shows nor tells that it lets it go.
    """
    await setup_integration(hass, mock_config_entry)
    coordinators = mock_config_entry.runtime_data.coordinators
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    entities = _device_entities(entity_registry, device.id)
    _named_twice(fake_device)

    for lists, *listed in [(CHILD_REMOVAL_LISTS + 1, TWIN_ID), *history]:
        caplog.clear()
        registry_events.clear()
        shown = coordinators.keys() & {HUB_CAMERA_ID, TWIN_ID}
        _relist(fake_device, _listed_as(*listed))
        for _ in range(lists):
            await advance(hass, freezer, HUB_UPDATE_INTERVAL)
            assert len(coordinators.keys() & {HUB_CAMERA_ID, TWIN_ID}) <= 1
            assert not device_registry.async_get_devices(
                identifiers={HUB_CAMERA, TWIN}
            )[1:]

    assert listed[0] in coordinators
    # The device is unlinked, then linked again, when its coordinator goes.
    replaced = shown != {listed[0]}
    assert ("Letting" in caplog.text) is replaced
    assert [
        event.data["changes"].keys()
        for event in registry_events
        if event.data["device_id"] == device.id
    ] == [{"via_device_id"}] * (2 if replaced else 0)
    assert coordinators[listed[0]].identifier == HUB_CAMERA_KEY
    assert coordinators[listed[0]].device_id == device.id
    assert _device_entities(entity_registry, device.id) == entities
    assert _available(hass, set(entities))


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_let_go_unlinked_by_hand(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera the hub lets go, whose device the user took off the hub.

    Every entity the hub provided leaves the device, which is kept, without
    link.
    """
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    assert _device_entities(entity_registry, device.id)
    coordinators = mock_config_entry.runtime_data.coordinators
    _relist(fake_device, _without(HUB_CAMERA_ID))
    for _ in range(CHILD_REMOVAL_LISTS - 1):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert HUB_CAMERA_ID in coordinators
    device_registry.async_update_device(device.id, via_device_id=None)

    await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    assert HUB_CAMERA_ID not in coordinators
    assert not _device_entities(entity_registry, device.id)
    assert device_registry.async_get(device.id).via_device_id is None


@pytest.mark.parametrize(
    ("kwargs", "weighed", "moves"),
    [
        pytest.param({}, False, False, id="enabled"),
        pytest.param({}, True, True, id="weighed"),
        pytest.param(
            {"disabled_by": ConfigEntryDisabler.USER}, False, True, id="disabled"
        ),
        pytest.param({"domain": "demo"}, False, True, id="other_domain"),
        pytest.param({"unique_id": None}, False, True, id="without_unique_id"),
    ],
)
async def test_place_device_that_stands_for_another_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    kwargs: dict[str, Any],
    weighed: bool,
    moves: bool,
) -> None:
    """Test the placement in a hub of a device that carries the key of another entry.

    An enabled entry of the integration keeps it, unless the hub weighed
    that entry and names its key.
    """
    mock_config_entry.add_to_hass(hass)
    own = (DOMAIN, _other_entry(hass, **kwargs).unique_id or "02:00:00:00:53:30")
    device = device_registry.async_get_or_create(
        config_entry_id=CAMERA_ENTRY_ID, identifiers={own, PRODUCT_LINK}
    )

    placed = async_place_device(
        hass,
        ENTRY_ID,
        identifiers={PRODUCT, PRODUCT_LINK},
        connections={PRODUCT_CONNECTION},
        name="Garden camera",
        lookup={own} if weighed else frozenset(),
    )

    assert (placed.id, placed.config_entry_id) == (
        device.id,
        ENTRY_ID if moves else CAMERA_ENTRY_ID,
    )
    assert placed.identifiers == {own, PRODUCT, PRODUCT_LINK}


async def test_place_device_takes_the_oldest_duplicate(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a product known by two devices of another entry, whose oldest one moves.

    It keeps the connections it had, beside the one the placement gives it.
    """
    mock_config_entry.add_to_hass(hass)
    _other_entry(hass)
    earlier = (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:53:31")
    oldest = device_registry.async_get_or_create(
        config_entry_id=CAMERA_ENTRY_ID,
        identifiers={PRODUCT_LINK},
        connections={earlier},
    )
    freezer.tick(60)
    device_registry.async_get_or_create(
        config_entry_id=CAMERA_ENTRY_ID, identifiers={PRODUCT}
    )

    placed = async_place_device(
        hass,
        ENTRY_ID,
        identifiers={PRODUCT, PRODUCT_LINK},
        connections={PRODUCT_CONNECTION},
        name="Garden camera",
    )

    assert (placed.id, placed.config_entry_id) == (oldest.id, ENTRY_ID)
    assert placed.connections == {earlier, PRODUCT_CONNECTION}


@pytest.mark.parametrize("age", [0, 60], ids=["same_instant", "older_alias"])
async def test_place_device_takes_an_identifier_before_an_alias(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    age: int,
) -> None:
    """Test a product known by several devices, all but one of which an alias finds.

    The one that carries an identifier of the product moves, although the
    others were created before it or at the same instant.
    """
    mock_config_entry.add_to_hass(hass)
    _other_entry(hass)
    aliases = {(DOMAIN, f"02:00:00:00:53:4{rank}") for rank in range(8)}
    for alias in aliases:
        device_registry.async_get_or_create(
            config_entry_id=CAMERA_ENTRY_ID, identifiers={alias}
        )
    freezer.tick(age)
    known = device_registry.async_get_or_create(
        config_entry_id=CAMERA_ENTRY_ID, identifiers={PRODUCT_LINK}
    )

    placed = async_place_device(
        hass,
        ENTRY_ID,
        identifiers={PRODUCT, PRODUCT_LINK},
        connections={PRODUCT_CONNECTION},
        name="Garden camera",
        lookup=aliases,
    )

    assert (placed.id, placed.config_entry_id) == (known.id, ENTRY_ID)


# Device id and key of a camera a hub lists in the tests of the entries that
# stand for it, and its link identifier under the hub.
LISTED_ID: Final = "5E7E"
LISTED_KEY: Final = "02:00:00:00:53:33"
LISTED_LINK: Final = link_identifier(HUB_KEY, LISTED_ID)


def _listed_child(*, general: bool = False, online: bool = True) -> Mock:
    """Return what the client of a hub tells of the camera it lists."""
    return Mock(info=Mock(device_id=LISTED_ID), general=general, online=online)


async def test_order_of_the_entries_of_a_camera(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a camera three entries stand for, whatever the order they were added in.

    The one whose key its device carries comes first, then the one whose
    camera reported the identifier the hub lists, then the one keyed by its
    MAC address.
    """
    mock_config_entry.add_to_hass(hass)
    for entry_id, unique_id, device_id in (
        ("by_key", LISTED_KEY, "other"),
        ("by_device_id", "02:00:00:00:53:32", LISTED_ID),
        ("linked", "02:00:00:00:53:31", "reset"),
    ):
        _other_entry(
            hass,
            entry_id=entry_id,
            unique_id=unique_id,
            data={CONF_DEVICE_ID: device_id},
        )
    device_registry.async_get_or_create(
        config_entry_id="linked",
        identifiers={(DOMAIN, LISTED_LINK), (DOMAIN, "02:00:00:00:53:31")},
    )

    claiming = async_claiming_entries(
        hass, mock_config_entry, device_id=LISTED_ID, key=LISTED_KEY, link=LISTED_LINK
    )
    entries = async_product_entries(
        hass,
        mock_config_entry,
        _listed_child(general=True),
        key=LISTED_KEY,
        link=LISTED_LINK,
    )

    assert [entry.entry_id for entry in claiming.values()] == [
        "linked",
        "by_device_id",
        "by_key",
    ]
    assert entries.owner == "linked"


@pytest.mark.parametrize("online", [True, False], ids=["within_reach", "out_of_reach"])
@pytest.mark.parametrize("owner", [CAMERA_ENTRY_ID, ENTRY_ID, None])
@pytest.mark.parametrize("state", ConfigEntryState)
async def test_holder_of_a_camera_by_the_state_of_its_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    state: ConfigEntryState,
    owner: str | None,
    online: bool,
) -> None:
    """Test which of a hub and the entry of a camera holds it, in each state of the entry.

    The entry keeps the camera while it owns its device, except one of the
    child list within reach of the hub, which goes to the hub while the setup
    of its entry fails. An entry that does not own the device holds the camera
    only once it is loaded.
    """
    mock_config_entry.add_to_hass(hass)
    own = _other_entry(hass, unique_id=LISTED_KEY, data={CONF_DEVICE_ID: LISTED_ID})
    own.mock_state(hass, state)
    if owner is not None:
        device_registry.async_get_or_create(
            config_entry_id=owner, identifiers={(DOMAIN, LISTED_KEY)}
        )
    holds = partial(
        async_product_entries, hass, mock_config_entry, key=LISTED_KEY, link=LISTED_LINK
    )

    for general in (True, False):
        child = _listed_child(general=general, online=online)
        assert (holds(child).holder is own) is (
            general
            or not online
            or state not in {ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_ERROR}
            if owner == CAMERA_ENTRY_ID
            else state is ConfigEntryState.LOADED
        )


async def test_entry_keeps_a_camera_it_knows_by_another_address(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a camera whose device carries the key of its own entry alone.

    The hub lists it with another MAC address, under the identifier the
    camera reported to its entry, which keeps it while it is set up again.
    """
    mock_config_entry.add_to_hass(hass)
    own = _other_entry(hass, data={CONF_DEVICE_ID: LISTED_ID})
    own.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    holds = partial(
        async_product_entries,
        hass,
        mock_config_entry,
        _listed_child(),
        key=LISTED_KEY,
        link=LISTED_LINK,
    )
    assert holds().holder is None

    device_registry.async_get_or_create(
        config_entry_id=CAMERA_ENTRY_ID, identifiers={(DOMAIN, own.unique_id)}
    )

    assert holds().holder is own


async def test_only_the_first_entry_of_a_camera_is_weighed(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a camera two entries stand for, the first of which cannot reach it.

    The hub relays for the camera: the other entry, which is loaded, does
    not get it in the place of the first one.
    """
    mock_config_entry.add_to_hass(hass)
    for entry_id, unique_id, device_id, state in (
        ("first", "02:00:00:00:53:31", LISTED_ID, ConfigEntryState.SETUP_RETRY),
        ("other", LISTED_KEY, "other", ConfigEntryState.LOADED),
    ):
        _other_entry(
            hass,
            entry_id=entry_id,
            unique_id=unique_id,
            data={CONF_DEVICE_ID: device_id},
        ).mock_state(hass, state)

    entries = async_product_entries(
        hass, mock_config_entry, _listed_child(), key=LISTED_KEY, link=LISTED_LINK
    )

    assert entries.holder is None
    assert {(DOMAIN, "02:00:00:00:53:31"), (DOMAIN, LISTED_KEY)} <= entries.aliases


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_hub_shows_what_it_links_until_its_first_relay(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test a hub that connected and has not relayed yet, which shows what it links."""
    mock_config_entry.add_to_hass(hass)
    name = CHILD_LIST[fake_device.dialect]
    connection = fake_device.gates[name] = Gate()
    starting = hass.async_create_task(hass.config_entries.async_setup(ENTRY_ID))
    await until_reached(starting, connection)
    connection.set()
    refresh = fake_device.gates[name] = Gate()
    await until_reached(starting, refresh)

    assert async_shows(hass, mock_config_entry, "any device")

    refresh.set()
    assert await starting
    assert not async_shows(hass, mock_config_entry, "any device")


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_in_both_lists_of_the_hub_first_seen_at_once(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test two cameras of a hub with one MAC address, which the child list one keeps."""
    _list_apart(
        fake_device,
        next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
        | {
            "device_id": UNLISTED_ID,
            "mac": fake_device.children[HUB_CAMERA_ID].identity["mac"],
        },
    )

    await setup_integration(hass, mock_config_entry)

    coordinators = mock_config_entry.runtime_data.coordinators
    assert coordinators[HUB_CAMERA_ID].identifier == HUB_CAMERA_KEY
    assert coordinators[UNLISTED_ID].identifier == link_identifier(HUB_KEY, UNLISTED_ID)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_with_a_device_of_its_own_entry_is_not_new(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera whose own entry has its device, which a hub adds beyond its limit."""
    _listed_with_the_hub_mac(fake_device)
    camera = fake_device.children[HUB_CAMERA_ID]
    own = _camera_entry(camera, device_id=camera.device_id)
    own.add_to_hass(hass)
    own.mock_state(hass, ConfigEntryState.LOADED)
    device_registry.async_get_or_create(
        config_entry_id=CAMERA_ENTRY_ID, identifiers={_root(own)}
    )

    with patch(ROOM_CONSTANT, 0):
        await setup_integration(hass, mock_config_entry)

    coordinators = mock_config_entry.runtime_data.coordinators
    assert HUB_CAMERA_ID in coordinators
    assert HUB_SENSOR_ID not in coordinators
    own.mock_state(hass, ConfigEntryState.NOT_LOADED)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_device_created_for_an_own_entry_is_named_after_it(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the device a hub creates for a camera that has an entry of its own."""
    own = _camera_entry(fake_device.children[HUB_CAMERA_ID])
    own.add_to_hass(hass)
    hass.config_entries.async_update_entry(own, title="Tree house")
    own.mock_state(hass, ConfigEntryState.LOADED)

    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, CAMERA_ENTRY_ID)
    assert device is not None
    assert device.name == "Tree house"
    own.mock_state(hass, ConfigEntryState.NOT_LOADED)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_of_an_own_entry_gone_from_the_hub_is_unlinked(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a camera with an entry of its own that left the hub while it was not loaded.

    The hub lets its device go after enough complete lists, without a
    coordinator for it: the device stays with its entry, without the link.
    """
    mock_config_entry.add_to_hass(hass)
    own = _other_entry(
        hass, data={CONF_KIND: TapoKasaDeviceKind.CAMERA, CONF_DEVICE_ID: UNLISTED_ID}
    )
    root = device_registry.async_get_or_create(
        config_entry_id=ENTRY_ID, identifiers={HUB_DEVICE}
    )
    gone = device_registry.async_get_or_create(
        config_entry_id=CAMERA_ENTRY_ID,
        identifiers={_root(own), (DOMAIN, link_identifier(HUB_KEY, UNLISTED_ID))},
        connections={(dr.CONNECTION_NETWORK_MAC, own.unique_id)},
        via_device_id=root.id,
    )

    await setup_integration(hass, mock_config_entry)
    for _ in range(CHILD_REMOVAL_LISTS):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)

    left = device_registry.async_get(gone.id)
    assert (left.config_entry_id, left.via_device_id) == (CAMERA_ENTRY_ID, None)


def _root_of(entry: TapoKasaConfigEntry) -> TapoKasaCoordinator:
    """Return the coordinator of the device a loaded entry reaches directly."""
    runtime = entry.runtime_data
    return runtime.coordinators[runtime.device.info.device_id]


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("linked", [False, True])
async def test_camera_that_moved_to_another_hub(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    linked: bool,
) -> None:
    """Test a camera a hub stops listing while another hub lists it.

    The first complete list without the camera ends what the hub shows,
    which lets the other one take the link. The hub that drops the camera
    first gives the other one its entities, none of which leaves the
    registry, and clears its own link alone.
    """
    await setup_integration(hass, mock_config_entry)
    second = await _set_up_second_hub(hass, aioclient_mock, fake_device)
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    root, taker = _root_of(mock_config_entry), _root_of(second)
    assert async_shows(hass, mock_config_entry, device.id)
    entities = {
        entity.entity_id: entity.id
        for entity in er.async_entries_for_device(
            entity_registry, device.id, include_disabled_entities=True
        )
    }
    changes = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)

    _relist(fake_device, _without(HUB_CAMERA_ID))
    await root.async_refresh()

    assert not async_shows(hass, mock_config_entry, device.id)
    for _ in range(CHILD_REMOVAL_LISTS - 2):
        await root.async_refresh()
    assert HUB_CAMERA_ID in mock_config_entry.runtime_data.coordinators
    if linked:
        device_registry.async_update_device(device.id, via_device_id=taker.device_id)
    await root.async_refresh()
    assert HUB_CAMERA_ID not in mock_config_entry.runtime_data.coordinators
    assert device_registry.async_get(device.id).via_device_id == (
        taker.device_id if linked else None
    )

    await taker.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    moved = device_registry.async_get(device.id)
    assert (moved.config_entry_id, moved.via_device_id) == (
        SECOND_HUB_ENTRY_ID,
        taker.device_id,
    )
    assert {change.data["action"] for change in changes} == {"update"}
    assert {
        entity.entity_id: entity.id
        for entity in er.async_entries_for_config_entry(
            entity_registry, SECOND_HUB_ENTRY_ID
        )
        if entity.device_id == device.id
    } == entities


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_left_to_a_hub_that_reloads(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera a hub leaves to another one that reloads at that moment.

    The other hub took the link as the first one no longer read its child
    list in full, and keeps it while its setup runs. It then gives the
    camera its coordinator on the same registry device, with the same
    entities, none of which left the registry meanwhile.
    """
    await setup_integration(hass, mock_config_entry)
    second = await _set_up_second_hub(hass, aioclient_mock, fake_device)
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    root, taker = _root_of(mock_config_entry), _root_of(second)
    before = {
        unique_id: entity.id
        for unique_id, entity in _camera_entities(entity_registry, device).items()
    }
    changes = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)
    fake_device.missing.add(CHILD_LIST[fake_device.dialect])
    await root.async_refresh()
    await taker.async_refresh()
    assert device_registry.async_get(device.id).via_device_id == taker.device_id

    assert await hass.config_entries.async_unload(SECOND_HUB_ENTRY_ID)
    async with second.setup_lock:
        await root.async_refresh()
    assert HUB_CAMERA_ID in root.listing.elsewhere
    assert HUB_CAMERA_ID not in mock_config_entry.runtime_data.coordinators
    assert await hass.config_entries.async_setup(SECOND_HUB_ENTRY_ID)
    await hass.async_block_till_done(wait_background_tasks=True)

    moved = device_registry.async_get(device.id)
    assert (moved.config_entry_id, moved.via_device_id) == (
        SECOND_HUB_ENTRY_ID,
        _root_of(second).device_id,
    )
    assert {change.data["action"] for change in changes} == {"update"}
    after = _camera_entities(entity_registry, moved)
    assert {unique_id: entity.id for unique_id, entity in after.items()} == before
    assert {entity.config_entry_id for entity in after.values()} == {
        SECOND_HUB_ENTRY_ID
    }


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.SWITCH]])
@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_that_moved_to_the_other_list_of_another_hub(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera a hub relays for that another hub lists apart.

    The two hubs share no entity of the camera: those the first one gives as
    it drops the camera leave once the other one read it.
    """
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    relayed = _camera_entities(entity_registry, device)
    second = await _set_up_second_hub(
        hass,
        aioclient_mock,
        fake_device,
        next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
        | {"mac": _camera_connection(fake_device.children[HUB_CAMERA_ID])[1]},
    )
    root, taker = _root_of(mock_config_entry), _root_of(second)

    _relist(fake_device, _without(HUB_CAMERA_ID))
    for _ in range(CHILD_REMOVAL_LISTS):
        await root.async_refresh()
    await taker.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    moved = device_registry.async_get(device.id)
    assert (moved.config_entry_id, moved.via_device_id) == (
        SECOND_HUB_ENTRY_ID,
        taker.device_id,
    )
    camera = second.runtime_data.coordinators[GARDEN_APART]
    assert (camera.identifier, camera.device_id) == (HUB_CAMERA_KEY, device.id)
    assert camera.provided
    assert _camera_entities(entity_registry, moved).keys() == camera.provided
    assert not relayed.keys() & camera.provided


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_link_not_taken_before_the_list_is_read_in_full(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a hub that did not read its own list in full while the other hub stops.

    The camera stays linked to the hub that is not loaded any more until the
    list of the other one, read in full, holds it.
    """
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    second = await _set_up_second_hub(hass, aioclient_mock, fake_device)
    taker = _root_of(second)
    assert await hass.config_entries.async_unload(ENTRY_ID)

    with patch(
        f"custom_components.{DOMAIN}.listing.listed_in_full", return_value=False
    ):
        await taker.async_refresh()
        assert device_registry.async_get(device.id).via_device_id == (
            device.via_device_id
        )
    await taker.async_refresh()

    assert device_registry.async_get(device.id).via_device_id == taker.device_id


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_pruning_spares_a_camera_the_client_keeps(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the device of a camera without a coordinator that the client still keeps."""
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)

    with patch.dict(mock_config_entry.runtime_data.coordinators):
        del mock_config_entry.runtime_data.coordinators[HUB_CAMERA_ID]
        _root_of(mock_config_entry)._async_prune_devices(apart=None)

    assert device_registry.async_get(device.id) == device


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_the_hub_knows_by_its_device_id_alone(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a camera listed with the MAC address of the hub that stops answering.

    Nothing but the identifier it reports tells it, not even its registry
    device: the hub relays for it, so that its entry reloads.
    """
    _listed_with_the_hub_mac(fake_device)
    camera = fake_device.children[HUB_CAMERA_ID]
    await setup_integration(hass, mock_config_entry)
    device = await _set_up_camera_entry(
        hass, aioclient_mock, wires, camera, camera.device_id
    )
    own = hass.config_entries.async_get_known_entry(CAMERA_ENTRY_ID)
    device_registry.async_update_device(device.id, new_identifiers={_root(own)})
    root = _root_of(own)

    with patch.object(root, "async_schedule_reload") as reload:
        root.async_handle_failure(TapoKasaConnectionError())

    reload.assert_called_once_with("a hub relays it")


@pytest.fixture(name="saves")
def saves_fixture() -> Generator[list[HomeAssistantError | str | None]]:
    """Note each write of the record of the hub, and fail those a test gives a failure for.

    The list holds what the next writes end with: the error that Home
    Assistant raises, or the one it only logs, and None for each one made
    once it is empty.
    """
    save, outcomes = Store.async_save, list[HomeAssistantError | str | None]()

    async def async_save(store: Store[Any], data: Any) -> None:
        """Write a record, or fail to."""
        if store.key != RECORD:
            await save(store, data)
            return
        if (outcome := next(filter(None, outcomes), None)) is None:
            outcomes.append(None)
            await save(store, data)
            return
        outcomes.remove(outcome)
        if isinstance(outcome, HomeAssistantError):
            raise outcome

    with patch.object(Store, "async_save", async_save):
        yield outcomes


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_record_written_only_when_it_changes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    saves: list[HomeAssistantError | str | None],
) -> None:
    """Test that neither a refresh nor a reload writes a record that stays the same."""
    await setup_integration(hass, mock_config_entry)
    for _ in range(10):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert await hass.config_entries.async_reload(ENTRY_ID)
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert saves == [None]

    _list_apart(
        fake_device, next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
    )
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert await hass.config_entries.async_reload(ENTRY_ID)
    assert saves == [None, None]


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (WriteError("No space left on device"), "No space left on device"),
        ("No space left on device", "it does not read back as it was written"),
    ],
    ids=["raised", "logged"],
)
async def test_record_that_cannot_be_written(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    saves: list[HomeAssistantError | str | None],
    failure: HomeAssistantError | str,
    reason: str,
) -> None:
    """Test a hub whose record Home Assistant cannot write for a while.

    The hub works all the same, tries again at each refresh until the record
    is written, and logs each run of failures once, whether Home Assistant
    raises the error of the write or only logs it.
    """
    saves.extend([failure] * 3)
    _list_apart(fake_device)
    await setup_integration(hass, mock_config_entry)
    root = _root_of(mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    await root.async_refresh()
    assert len(saves) == 1
    assert root.last_update_success
    assert RECORD not in hass_storage
    await root.async_refresh()
    await root.async_refresh()

    assert saves == [None]
    assert HUB_CAMERA_ID in hass_storage[RECORD]["data"]["products"]
    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.ERROR
    ] == [
        "Could not store which cameras and doorbells Hallway hub lists, which is "
        f"tried again at its next refresh: {reason}"
    ]

    saves.append(failure)
    _list_apart(
        fake_device, next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
    )
    await root.async_refresh()
    assert len(hass_storage[RECORD]["data"]["products"]) == 1
    await root.async_refresh()
    assert len(hass_storage[RECORD]["data"]["products"]) == 2
    assert caplog.text.count("Could not store which cameras") == 2


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("log_hunt")
async def test_record_changed_while_it_is_read_back(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    saves: list[HomeAssistantError | str | None],
) -> None:
    """Test a record written again while a relay reads its own back.

    The hub lists one more camera as another hub that showed its first one is
    removed. The first relay reads what the second one wrote, which is no
    failed write: nothing is logged, and nothing is written again. The sweep
    of the entities the removal gives the hub may write the record once more
    before the second relay, so the writes are counted from that relay on.
    """
    _list_apart(fake_device)
    await _set_up_second_hub(hass, aioclient_mock, fake_device)
    await setup_integration(hass, mock_config_entry)
    assert not saves
    root, listed = (
        _root_of(mock_config_entry),
        next(general_entries(FakeDevice.load(GENERAL_HUB).responses)),
    )
    load, reading, released = Store.async_load, AsyncEvent(), AsyncEvent()

    async def async_load(store: Store[Any]) -> Any:
        """Read a record back, the first one once the test lets it."""
        if store.key == RECORD and not reading.is_set():
            reading.set()
            await released.wait()
        return await load(store)

    _list_apart(fake_device, listed)
    with patch.object(Store, "async_load", async_load):
        refresh = hass.loop.create_task(root.async_refresh())
        await reading.wait()
        assert await hass.config_entries.async_remove(SECOND_HUB_ENTRY_ID)
        while HUB_CAMERA_ID not in hass_storage[RECORD]["data"]["products"]:
            await sleep(0)
        written = [*saves]
        released.set()
        await refresh
    await root.async_refresh()

    assert saves == written
    assert hass_storage[RECORD]["data"]["products"].keys() == {
        HUB_CAMERA_ID,
        listed["device_id"],
    }


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("log_hunt")
async def test_hub_removed_while_a_refresh_relays(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a hub entry removed while a refresh an action asked for relays.

    The hub gives a camera another coordinator, since its registry device
    left, and lists one more. The refresh outlives the entry, whose removal
    does not wait for it: it places no device and writes no record for it,
    and logs nothing.
    """
    _list_apart(fake_device)
    await setup_integration(hass, mock_config_entry)
    media = _root_of(mock_config_entry).media
    device_registry = dr.async_get(hass)
    camera = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    device_registry.async_remove_device(camera.id)
    _list_apart(
        fake_device, next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
    )
    leave, leaving, released = media.async_forget, AsyncEvent(), AsyncEvent()

    async def async_leave_slowly(device_id: str) -> None:
        """Leave the media session of a device, the first one once the test lets it."""
        if not leaving.is_set():
            leaving.set()
            await released.wait()
        await leave(device_id)

    with patch.object(media, "async_forget", async_leave_slowly):
        refresh = hass.loop.create_task(_root_of(mock_config_entry).async_refresh())
        while not leaving.is_set():
            await sleep(0)
        assert RECORD in hass_storage
        removal = hass.loop.create_task(hass.config_entries.async_remove(ENTRY_ID))
        while hass.config_entries.async_get_entry(ENTRY_ID) is not None:
            await sleep(0)
        released.set()
        await gather(refresh, removal)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert RECORD not in hass_storage
    assert not device_registry.devices


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("log_hunt")
async def test_hub_removed_while_a_refresh_writes_its_record(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a hub entry removed before its record, just written, is read back.

    The refresh an action asked for outlives the entry, whose record goes
    with it: the write did not fail, so that nothing is logged.
    """
    _list_apart(fake_device)
    await setup_integration(hass, mock_config_entry)
    _list_apart(
        fake_device, next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
    )
    save, written, released = Store.async_save, AsyncEvent(), AsyncEvent()

    async def async_save_slowly(store: Store[Any], data: Any) -> None:
        """Write a store, then let the test act before the first is read back."""
        await save(store, data)
        if not written.is_set():
            written.set()
            await released.wait()

    with patch.object(Store, "async_save", async_save_slowly):
        refresh = hass.loop.create_task(_root_of(mock_config_entry).async_refresh())
        await written.wait()
        await hass.config_entries.async_remove(ENTRY_ID)
        released.set()
        await refresh
    await hass.async_block_till_done(wait_background_tasks=True)

    assert RECORD not in hass_storage


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_record_changed_while_it_is_written(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a record that is changed back while its write goes on.

    A camera whose entities are left to sweep has the record written, and is
    done with before the write ends: the record written next no longer holds
    it, whenever the next relay comes.
    """
    await setup_integration(hass, mock_config_entry)
    root = _root_of(mock_config_entry)
    save, writing, released = Store.async_save, AsyncEvent(), AsyncEvent()

    async def async_save_held(store: Store[Any], data: Any) -> None:
        """Write a store, the first record of the hub once the test lets it go."""
        if store.key == RECORD and not writing.is_set():
            writing.set()
            await released.wait()
        await save(store, data)

    with patch.object(Store, "async_save", async_save_held):
        root.record.inherited.add(HUB_CAMERA_KEY)
        write = hass.loop.create_task(root.record.async_save())
        await writing.wait()
        root.record.inherited.discard(HUB_CAMERA_KEY)
        released.set()
        await write

    assert hass_storage[RECORD]["data"] == {
        "products": {HUB_CAMERA_ID: {"key": HUB_CAMERA_KEY, "apart": False}},
        "inherited": [],
    }


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("starting", [False, True], ids=["running", "starting"])
async def test_record_holds_what_was_swept_until_the_registry_is_stored(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    starting: bool,
) -> None:
    """Test that no start finds an entity back whose key the record dropped.

    Home Assistant stores the entity registry some time after the hub removed
    the entity, later still while it starts, as each change puts the write off.
    """
    await setup_integration(hass, mock_config_entry)
    root = _root_of(mock_config_entry)
    left = entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"{HUB_CAMERA_KEY}_left",
        config_entry=mock_config_entry,
        device_id=root.coordinators[HUB_CAMERA_ID].device_id,
    )
    await advance(hass, freezer, REGISTRIES_STORED)

    def held() -> tuple[bool, bool]:
        """Tell whether the storage holds the key, then the entity."""
        return HUB_CAMERA_KEY in hass_storage[RECORD]["data"]["inherited"], any(
            entity["id"] == left.id
            for entity in hass_storage[er.STORAGE_KEY]["data"]["entities"]
        )

    assert held() == (False, True)
    if starting:
        hass.set_state(CoreState.starting)
    root.record.inherited.add(HUB_CAMERA_KEY)
    async_dispatcher_send(hass, SIGNAL_INHERITED.format(ENTRY_ID))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entity_registry.async_get(left.entity_id) is None
    if starting:
        await advance(hass, freezer, timedelta(seconds=SAVE_DELAY_LONG - 1))
        entity_registry.async_get_or_create(SWITCH_DOMAIN, "guest", "last")
        hass.set_state(CoreState.running)
    assert held() == (True, True)

    seen = []
    for _ in range(2 * REGISTRIES_STORED // HUB_UPDATE_INTERVAL):
        await advance(hass, freezer, HUB_UPDATE_INTERVAL)
        seen.append(held())
    assert (False, True) not in seen
    assert seen[-1] == (False, False)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_of_a_removed_hub_is_recorded_at_once(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the record of a hub that takes the camera of a hub the user removes.

    The removal of that entry gives the hub the camera, on the device it had
    and with its entities, which the hub sorts out by the key it writes in its
    record with the camera, before any refresh.
    """
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(HUB_CAMERA, ENTRY_ID)
    await _set_up_second_hub(hass, aioclient_mock, fake_device)
    record = f"{DOMAIN}.{SECOND_HUB_ENTRY_ID}"
    assert record not in hass_storage

    assert await hass.config_entries.async_remove(ENTRY_ID)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get(device.id).config_entry_id == SECOND_HUB_ENTRY_ID
    assert hass_storage[record]["data"] == {
        "products": {HUB_CAMERA_ID: {"key": HUB_CAMERA_KEY, "apart": False}},
        "inherited": [HUB_CAMERA_KEY],
    }


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_entry_added_as_the_hub_ends_its_setup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the entry of a camera that comes while the hub sets its platforms up.

    The hub follows the entries from then on only: the end of its setup
    hands the camera over, before any refresh.
    """
    own = _camera_entry(fake_device.children[HUB_CAMERA_ID])
    forward = hass.config_entries.async_forward_entry_setups

    async def async_add_meanwhile(entry: ConfigEntry, platforms: Any) -> None:
        """Add the entry of the camera once the platforms are set up."""
        await forward(entry, platforms)
        own.add_to_hass(hass)
        own.mock_state(hass, ConfigEntryState.LOADED)

    with patch.object(
        hass.config_entries, "async_forward_entry_setups", async_add_meanwhile
    ):
        await setup_integration(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    (device,) = device_registry.async_get_devices(identifiers={HUB_CAMERA})
    assert device.config_entry_id == CAMERA_ENTRY_ID
    own.mock_state(hass, ConfigEntryState.NOT_LOADED)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_back_before_the_hub_ends_its_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the entry of a camera removed as the last part of the hub starts.

    The setup of the hub has read its devices by then: the relay reads the
    camera at once, rather than at its next refresh, minutes later.
    """
    own = _camera_entry(fake_device.children[HUB_CAMERA_ID])
    own.add_to_hass(hass)
    own.mock_state(hass, ConfigEntryState.LOADED)

    async def async_remove_meanwhile(
        _hass: HomeAssistant, entry: TapoKasaConfigEntry
    ) -> None:
        """Remove the entry of the camera, then wait for the hub to take it."""
        coordinators = entry.runtime_data.coordinators
        assert coordinators[HUB_CAMERA_ID].held
        own.mock_state(hass, ConfigEntryState.NOT_LOADED)
        await hass.config_entries.async_remove(CAMERA_ENTRY_ID)
        async with timeout(10):
            while (camera := coordinators.get(HUB_CAMERA_ID)) is None or camera.held:
                await sleep(0)
        assert entry.state is ConfigEntryState.SETUP_IN_PROGRESS

    with patch("custom_components.tapo_kasa.async_start_rings", async_remove_meanwhile):
        await setup_integration(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    (device,) = device_registry.async_get_devices(identifiers={HUB_CAMERA})
    assert device.config_entry_id == ENTRY_ID
    assert _available(
        hass,
        {
            entity.entity_id
            for entity in _camera_entities(entity_registry, device).values()
            if not entity.disabled_by
        },
    )
