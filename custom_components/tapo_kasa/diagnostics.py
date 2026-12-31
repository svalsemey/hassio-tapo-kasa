"""Diagnostics of the Tapo / Kasa integration.

The diagnostics of a config entry hold the entry itself, how its setup stands
and one block per device of the entry, the device reached directly first, then
the devices a hub relays for. The setup is told by the state of the entry and,
when it failed, by the name of the failure: the entries that do not load are
the ones a file is asked for the most. The blocks are None, never an empty
list, as long as no setup got to read the device. A setup that fails while it
reads the device leaves its blocks to the file until another one gets that far,
even when a later one does not reach the device: the state of the entry tells
that they may be old.

A block tells what the device is (model, kind, category, versions, power
source, negotiated components), how its coordinator fares (availability,
outcome, failures in a row and interval of the refreshes), which reads the
device refused and when they are sent again, and what the device answered to
the last refresh, read by read, so that a value an entity shows can be traced
back to the answer it comes from.

A hub adds the state of its child list (whether the last one was read in full,
the incomplete lists in a row, the devices missing from the latest complete
lists and not yet removed), the same state of the list of the cameras a camera
hub lists apart from its child list when it reads one, with whether the hub
refused that list for good, as a request it does not know, rather than for a
while, which the reads refused tell with their hold, the category and model of
the devices it lists that the integration leaves to it, such as infrared
remotes, the model and kind of each device it relays for or would relay for,
with whether another entry of the integration owns that device, whether the hub
leaves it to another hub that shows it or waits until it drops an earlier
listing of it, whether its latest relay showed it and whether the search of the
network offered it in this setup of the entry, the pace of the poller of the
trigger logs of its devices, and that search: how many cameras it waits for,
how many cameras and other devices it offered, when it last ran and whether it
swept the network of the hub, never an address it found. A device paired with a
hub adds the entry the hub lists it with, whether the hub lists it apart from
its child list, whether its trigger log is followed from a known entry, whether
another entry owns its registry device, whether that device is known by the
hardware address of the product or by the hub, and whether it is linked to a
hub. The device reached directly tells whether its registry device is linked to
a hub of the integration. Nothing of a trigger log itself is reported, and nor
are the keys the registry knows the devices by.

An entry that follows the detections of its device tells whether they are
received, the failures in a row otherwise, how many messages it received, how
many pulls the device refused, how many pulls and renewals it never answered,
how many signs of another client it met lately and whether that client is
reported, which detections the device repeats while they last and how many of
them ended because it no longer repeated them. The sources of the detections,
which name the lenses and the rules of the device, are left out.

An entry that relays the live video of its device tells, for each stream played
since its setup, how many readers it has now, how many sessions the relay
opened with the device for it, the codecs of its tracks and what keeps it from
its readers. The local address of the relay, its port and the key that opens it
are left out.

Nothing that identifies the user, the network or the device leaves the
integration. The identity block is built from the fields that are safe to
share, and everything else goes through the key based masking of Home
Assistant: an answer keeps its shape, its settings, its capability flags and
its error codes, and loses its names, addresses, identifiers, pairing secrets
and location. A device sometimes files settings under a hardware address;
such member names are replaced as well, since masking only looks at values.

The failure of a refresh and the trouble of a stream are reported by the name
of the type of the client error behind them alone: its text is written for the
user, and the cause is in the log.
"""

from collections.abc import Mapping
from dataclasses import asdict
import re
from typing import Any, Final

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .client import LENSED_KINDS, TapoKasaDevice, TapoKasaError, TapoKasaRelay, catalog
from .const import CONF_STREAM_PASSWORD, CONF_STREAM_USERNAME, DOMAIN
from .coordinator import (
    TapoKasaConfigEntry,
    TapoKasaCoordinator,
    TapoKasaRuntimeData,
    TapoKasaSearchState,
    TapoKasaTriggerPoller,
)
from .hub import TapoKasaHubCoordinator
from .identity import link_identifier
from .products import async_linking_entry

# Members whose value is masked wherever they appear, in the config entry and
# in the answers of a device. The names are the ones the two dialects use, so
# several of them stand for the same thing. Masking matches names exactly:
# each spelling is listed.
TO_REDACT: Final = frozenset(
    {
        # Config entry: accounts, address, and the name and hardware address
        # of the device, kept as title, unique id and discovery keys.
        CONF_HOST,
        CONF_PASSWORD,
        CONF_STREAM_PASSWORD,
        CONF_STREAM_USERNAME,
        CONF_USERNAME,
        "discovery_keys",
        "title",
        "unique_id",
        # Registry identities of devices, which carry hardware addresses.
        "connections",
        "identifiers",
        # Names given by the user to devices, lenses, presets, messages and
        # the keys of an infrared remote.
        "alias",
        "chn_alias",
        "chn_name",
        "dev_name",
        "device_alias",
        "device_name",
        "display_name",
        "name",
        "nickname",
        # Identifiers of a device, which its config entry keeps as well, of
        # the sensor a valve follows, of the hub that leads the Matter
        # controllers of the home, of its hardware and firmware builds, of
        # the events it logs, and the Matter pairing codes printed on it.
        "barcode",
        "dev_id",
        "device_id",
        "eventId",
        "fw_id",
        "hw_desc",
        "hw_id",
        "matter_controller_leader_dev_id",
        "oem_id",
        "original_device_id",
        "parent_device_id",
        "setup_code",
        "setup_payload",
        "temp_sensor_device_id",
        # Addresses on the local network and on the radio link of a hub.
        "ext_addr",
        "gateway",
        "ip",
        "ipaddr",
        "local_ip",
        catalog.MAC_ADDRESS,
        catalog.PAIR_LIST_KEY,
        "netmask",
        "short_addr",
        "subg_phyid",
        # Wi-Fi network the device is connected to, and the backup network a
        # camera hub may keep for a camera.
        "backup_wifi",
        "bssid",
        "connect_ssid",
        "current_ssid",
        "ssid",
        # Account the device is bound to, secrets of a session and the key a
        # hub shares with its devices.
        "account",
        "cnonce",
        "email",
        "key",
        "master_key",
        "nonce",
        "owner",
        "stok",
        "token",
        "user_id",
        # Times a device was paired, which date the setup of the home.
        "lastOnboardingTimestamp",
        "onboarding_timestamp",
        # Location, and the time settings that reveal it: region, time zone,
        # offset from UTC, local time, daylight saving rule, and the night
        # period of the status LED of a hub, which the hub works out from the
        # sunset and sunrise of its place: the length of the period gives the
        # latitude and its middle the longitude. The rule of the LED and the
        # offsets the user sets on the period are kept.
        "end",
        "end_time",
        "latitude",
        "local_time",
        "location",
        "longitude",
        "region",
        "start",
        "start_time",
        "time_diff",
        "timezone",
        "zone_id",
    }
)

# Member name that is a hardware address or a device identifier: at least six
# bytes in hexadecimal, with or without separators.
_ADDRESS: Final = re.compile(r"(?:[0-9A-Fa-f]{2}[:-]?){6,}")

# Placeholders of a setup failure that are shown: the code and the method of a
# request the device refused, and the minutes its logins stay suspended. Any
# other one may hold a name the user gave, an address or the text of an error.
_SHOWN_PLACEHOLDERS: Final = frozenset({"code", "method", "minutes"})

# Members of a child list entry that name what a device is, in either dialect.
_WHAT: Final = ("category", "model", "device_model")


def _mask_address_names(data: Any) -> Any:
    """Return a JSON value whose members named after an address are renamed.

    Such a member is named after its rank among its siblings, which keeps
    the members of an object apart.
    """
    if isinstance(data, Mapping):
        return {
            f"{REDACTED}_{rank}"
            if _ADDRESS.fullmatch(key)
            else key: _mask_address_names(value)
            for rank, (key, value) in enumerate(data.items(), 1)
        }
    if isinstance(data, list):
        return [_mask_address_names(item) for item in data]
    return data


def _masked(data: Any) -> Any:
    """Return a JSON value without what identifies the user, network or device."""
    return async_redact_data(_mask_address_names(data), TO_REDACT)


def _error_name(error: BaseException | None) -> str | None:
    """Return the type name of the client error behind a failure, None without one.

    A refresh that fails raises the error of Home Assistant that carries the
    client error as its cause, which is the one that tells what went wrong;
    a failure kept through holds the client error itself.
    """
    if error is None:
        return None
    cause = error.__cause__
    return type(
        cause
        if isinstance(error, HomeAssistantError) and isinstance(cause, TapoKasaError)
        else error
    ).__name__


def _setup_diagnostics(entry: TapoKasaConfigEntry) -> dict[str, Any]:
    """Return the state of an entry and the failure of its setup, None without one.

    The failure is named by its translation key alone: its text, which holds
    the placeholders, is left out. An error the integration did not foresee
    has no key, so that a setup in error without a failure sends to the log.
    """
    return {
        "state": entry.state.value,
        "failure": entry.error_reason_translation_key,
        "placeholders": {
            name: value if name in _SHOWN_PLACEHOLDERS else REDACTED
            for name, value in (
                entry.error_reason_translation_placeholders or {}
            ).items()
        },
    }


def _skipped(coordinator: TapoKasaCoordinator) -> list[Any]:
    """Return what the devices a hub lists without the integration driving them are.

    These are the devices of a category or a family the integration leaves
    to the hub, such as infrared remotes, the entries without an identifier
    and those of the devices whose latest entry the client skipped as
    malformed: only their category and model are reported.
    """
    # A list rather than a set: the identifier of an entry may be any JSON
    # value, which a set could not look up.
    driven = [
        child.info.device_id
        for child in coordinator.device.children
        if not child.malformed
    ]
    return [
        _masked({name: entry[name] for name in _WHAT if name in entry})
        for query, path in catalog.LISTED_DEVICES
        if isinstance(entries := coordinator.data.get(query, *path), list)
        for entry in entries
        if isinstance(entry, dict) and entry.get("device_id") not in driven
    ]


def _paired(
    coordinator: TapoKasaHubCoordinator,
    child: TapoKasaDevice,
    search: TapoKasaSearchState,
) -> dict[str, Any]:
    """Return what a device a hub lists is and how the hub stands for it.

    Whether the latest relay showed a camera or a doorbell is read from its
    registry device, which carries the link identifier of the device under
    the hub, whichever entry owns it and whether the hub gives the device a
    coordinator or not; None for any other device, which no other entry can
    hold, so that the relay keeps no such record of it. The device was found
    on the network when the search offered it, by the address the hub lists
    it with, in this setup of the hub entry.
    """
    device_id, listing = child.info.device_id, coordinator.listing
    shown = (listing.shown or {}).values()
    return {
        "model": child.info.model,
        "kind": child.info.kind,
        "general": child.general,
        "held": (paired := coordinator.coordinators.get(device_id)) is not None
        and paired.held,
        "elsewhere": device_id in listing.elsewhere,
        "waiting": device_id in listing.waiting,
        "shown": None
        if child.info.kind not in LENSED_KINDS
        else any(
            device.id in shown
            for device in dr.async_get(coordinator.hass).async_get_devices(
                identifiers={
                    (DOMAIN, link_identifier(coordinator.identifier, device_id))
                }
            )
        ),
        "found_on_network": child.listed_mac in search.offered,
    }


def _search_diagnostics(search: TapoKasaSearchState) -> dict[str, Any]:
    """Return the counts of the search of the cameras a hub lists."""
    return {
        "waiting": search.waiting,
        "found": search.found,
        "others": search.others,
        "last_search": None
        if search.last_search is None
        else search.last_search.isoformat(),
        "swept": search.swept,
    }


def _hub_diagnostics(
    coordinator: TapoKasaCoordinator, triggers: TapoKasaTriggerPoller | None
) -> dict[str, Any] | None:
    """Return the state of the lists, the devices, the poller and the search of a hub.

    Each device the hub lists is told by its model and kind alone, with
    whether another entry owns it, whether the hub leaves it to another hub
    or waits for an earlier listing of it to go, whether the latest relay
    showed it, for a camera or a doorbell, and whether the search of the
    network offered it. Any other device has no list and gives None.
    """
    if (
        not isinstance(coordinator, TapoKasaHubCoordinator)
        or (state := coordinator.device.list_state) is None
    ):
        return None
    search = coordinator.config_entry.runtime_data.search
    # Only a hub reads lists, and its setup always starts the search of the
    # cameras it lists and the poller of the trigger logs of its devices.
    assert search is not None and triggers is not None
    return {
        "child_list": asdict(state),
        "general_list": None
        if (general := coordinator.device.general_state) is None
        else asdict(general) | {"refused": coordinator.device.general_refused},
        "skipped": _skipped(coordinator),
        "paired": [
            _paired(coordinator, child, search) for child in coordinator.device.children
        ],
        "trigger_poller": {
            "delay": triggers.delay,
            "last_cycle": triggers.last_cycle,
            "batching": triggers.batching,
        },
        "camera_search": _search_diagnostics(search),
    }


def _pairing_diagnostics(
    coordinator: TapoKasaCoordinator, triggers: TapoKasaTriggerPoller | None
) -> dict[str, Any] | None:
    """Return how the hub lists a device paired with it, and how it is registered.

    The key of the registry device is the hardware address of the product,
    or the link identifier of the device under the hub for a product known
    by no address of its own. A device reached directly has no hub and gives
    None.
    """
    if coordinator.hub is None:
        return None
    # Only a hub pairs devices, and its setup always starts the poller of
    # their trigger logs.
    assert triggers is not None
    device = coordinator.device
    return {
        "entry": _masked(device.entry),
        "general": device.general,
        "armed": triggers.armed(device.info.device_id),
        "held": coordinator.held,
        "key": "address" if coordinator.identifier != coordinator.link else "scoped",
        "linked": (registered := coordinator.async_device_entry()) is not None
        and registered.via_device_id is not None,
    }


def _device_diagnostics(
    coordinator: TapoKasaCoordinator, triggers: TapoKasaTriggerPoller | None
) -> dict[str, Any]:
    """Return the identity, the refresh state and the last answers of a device.

    Each answer is masked on its own, so that a read named like a masked
    member, such as the one of the time zone, keeps its other settings. The
    link of the registry device to a hub is told for the device reached
    directly alone, the pairing block telling it for a paired device.
    """
    info = (device := coordinator.device).info
    return {
        "info": {
            "model": info.model,
            "kind": info.kind,
            "category": info.category,
            "device_type": info.device_type,
            "hw_version": info.hw_version,
            "sw_version": info.sw_version,
            "battery_powered": info.battery_powered,
            "child": info.parent_id is not None,
            "lenses": list(device.lenses),
            "components": dict(info.components),
        },
        "coordinator": {
            "online": coordinator.online,
            "last_update_success": coordinator.last_update_success,
            "last_exception": _error_name(coordinator.last_exception),
            "failures": coordinator.failures,
            "update_interval": (interval := coordinator.update_interval)
            and interval.total_seconds(),
        },
        "backoff": {
            key: {"failures": backoff.failures, "retry_in": round(backoff.retry_in)}
            for key, backoff in device.backoff.items()
        },
        "hub": _hub_diagnostics(coordinator, triggers),
        "pairing": _pairing_diagnostics(coordinator, triggers),
        "hub_link": None
        if coordinator.hub is not None
        else (registered := coordinator.async_device_entry()) is not None
        and async_linking_entry(coordinator.hass, registered) is not None,
        "snapshot": {
            key: _masked(result) for key, result in coordinator.data.values.items()
        },
    }


def _video_diagnostics(relay: TapoKasaRelay) -> dict[str, Any]:
    """Return the state of each stream the relay played since the setup."""
    return {
        stream: {
            "readers": state.readers,
            "sessions": state.sessions,
            "codecs": list(state.codecs),
            "trouble": _error_name(state.trouble),
        }
        for stream, state in relay.states().items()
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TapoKasaConfigEntry
) -> dict[str, Any]:
    """Return the diagnostics of a config entry, loaded or not.

    The setup gives an entry its runtime data once the device is connected,
    and Home Assistant takes them back as a loaded entry unloads.
    """
    diagnostics = {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "setup": _setup_diagnostics(entry),
    }
    runtime: TapoKasaRuntimeData | None = getattr(entry, "runtime_data", None)
    if runtime is None:
        return diagnostics | {"devices": None}
    return (
        diagnostics
        | {
            "devices": [
                _device_diagnostics(coordinator, runtime.triggers)
                for coordinator in runtime.coordinators.values()
            ]
        }
        | ({} if runtime.events is None else {"events": asdict(runtime.events.state)})
        | (
            {}
            if runtime.relay is None
            else {"live_video": _video_diagnostics(runtime.relay)}
        )
    )
