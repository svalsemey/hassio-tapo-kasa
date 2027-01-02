"""Repair issue of the detection sensors left disabled while the detection is on.

Home Assistant keeps a sensor as it was when first registered, and an entry can
leave its new entities disabled, so that the user sees nothing of a detection
that works. An integration never enables an entity by itself: one issue per
camera lists these sensors, and its fix flow enables them.

A sensor is listed while the integration disabled it, its switch is enabled and
the detection was last read as turned on. One the user disabled is a choice.
Without an enabled switch, nothing is sure to read the position again, and the
issue could stay once the detection is turned off.
"""

from collections.abc import Mapping, Set as AbstractSet
from typing import Final

from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from .binary_sensor import DETECTIONS
from .client import TapoKasaSnapshot
from .const import DOMAIN
from .coordinator import TapoKasaConfigEntry, TapoKasaCoordinator
from .entity import TapoKasaEntityDescription, entity_unique_id
from .events import stream_credentials
from .issues import (
    TapoKasaIssue,
    TapoKasaIssueData,
    async_clear_issue,
    async_raise_issue,
    issue_id,
)
from .switch import SWITCHES

# Detections whose position is read, each with the switch that sets it.
_WATCHED: Final = tuple(
    (
        detection,
        next(
            switch
            for switch in SWITCHES
            if (switch.query, switch.path) == (detection.query, detection.position)
        ),
    )
    for detection in DETECTIONS
    if detection.position is not None
)

# Members of a registry entry the issue depends on: what disables the entity,
# and the name the user gave it.
_FOLLOWED: Final = frozenset({"disabled_by", "name"})


def sensor_ids(data: TapoKasaIssueData | None) -> list[str]:
    """Return the registry ids of the sensors an issue lists, none without data."""
    return [] if data is None else str(data["sensors"]).split(",")


@callback
def _async_issue(
    hass: HomeAssistant, entry: TapoKasaConfigEntry
) -> ir.IssueEntry | None:
    """Return the issue of an entry, None without one."""
    return ir.async_get(hass).async_get_issue(
        DOMAIN, issue_id(TapoKasaIssue.DETECTION_SENSORS_DISABLED, entry.entry_id)
    )


@callback
def _async_left_disabled(
    hass: HomeAssistant, root: TapoKasaCoordinator, once_disabled: AbstractSet[str]
) -> dict[str, er.RegistryEntry]:
    """Return the sensors the integration disabled whose switch is enabled.

    They are given by detection, in the order of the detections. A switch that
    was disabled since the setup does not count, even enabled again.
    """
    registry = er.async_get(hass)

    def registered(
        domain: Platform, description: TapoKasaEntityDescription
    ) -> er.RegistryEntry | None:
        """Return the registry entry of an entity of the device, None without one."""
        entity_id = registry.async_get_entity_id(
            domain, DOMAIN, entity_unique_id(root, description, None)
        )
        return None if entity_id is None else registry.async_get(entity_id)

    return {
        detection.key: sensor
        for detection, switch in _WATCHED
        if (sensor := registered(Platform.BINARY_SENSOR, detection)) is not None
        and sensor.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        and (switched := registered(Platform.SWITCH, switch)) is not None
        and switched.disabled_by is None
        and switched.entity_id not in once_disabled
    }


def _positions(snapshot: TapoKasaSnapshot) -> dict[str, bool]:
    """Return whether each detection is turned on, for those the snapshot tells."""
    return {
        detection.key: on
        for detection, _ in _WATCHED
        if (on := detection.turned_on(snapshot)) is not None
    }


@callback
def _async_report(
    hass: HomeAssistant,
    root: TapoKasaCoordinator,
    positions: Mapping[str, bool],
    once_disabled: AbstractSet[str],
    resumed: AbstractSet[str] = frozenset(),
) -> None:
    """Raise, change or delete the issue of an entry, by its last known positions.

    A sensor the issue lists stays on it until its position is read. An issue the
    user ignored is only shown again when it lists a detection that resumed, that
    is one just turned on again. After a restart, Home Assistant no longer knows
    what the issue listed and does not show it: it is left as it is until every
    position is read, since deleting it would forget that the user ignored it.
    """
    entry = root.config_entry
    issue = _async_issue(hass, entry)
    told = sensor_ids(None if issue is None else issue.data)
    disabled = _async_left_disabled(hass, root, once_disabled)
    if listed := {
        key: sensor
        for key, sensor in disabled.items()
        if positions.get(key, sensor.id in told)
    }:
        async_raise_issue(
            hass,
            TapoKasaIssue.DETECTION_SENSORS_DISABLED,
            entry_id=entry.entry_id,
            identifier=entry.entry_id,
            name=entry.title,
            data={"sensors": ",".join(sensor.id for sensor in listed.values())},
            again=not resumed.isdisjoint(listed),
            sensors="\n".join(
                f"- {sensor.name or sensor.original_name or sensor.entity_id}"
                for sensor in listed.values()
            ),
        )
    elif told or disabled.keys() <= positions.keys():
        async_clear_issue(
            hass, TapoKasaIssue.DETECTION_SENSORS_DISABLED, entry.entry_id
        )


@callback
def _async_concerned(data: er.EventEntityRegistryUpdatedData) -> bool:
    """Tell whether a change of the entity registry may change the issue."""
    return data["action"] != "update" or not _FOLLOWED.isdisjoint(data["changes"])


@callback
def async_leave_disabled_sensors(
    hass: HomeAssistant, entry: TapoKasaConfigEntry
) -> None:
    """Delete the issue of an entry set up without receiving any detection.

    One the user ignored stays as long as the entry has the camera account: a
    doorbell whose wiring fails runs on its battery for a time, and would show the
    issue again once the power is back.
    """
    if (issue := _async_issue(hass, entry)) is not None and (
        issue.dismissed_version is None or stream_credentials(entry.data) is None
    ):
        async_clear_issue(
            hass, TapoKasaIssue.DETECTION_SENSORS_DISABLED, entry.entry_id
        )


@callback
def async_follow_disabled_sensors(
    hass: HomeAssistant, entry: TapoKasaConfigEntry, root: TapoKasaCoordinator
) -> None:
    """Keep the issue of the sensors left disabled up to date until the unload.

    The root is the coordinator of the camera reached directly. The issue is
    weighed as the entry is set up, then each time the camera is read with another
    position of a detection or a registered entity changes. Nothing is asked of
    the camera for it. The unload leaves the issue as it is, so that one the user
    ignored stays ignored through a reload.
    """
    # Last known position of each detection: one no longer read stays, since it
    # does not tell that the detection was turned off.
    positions = _positions(root.data)
    # Entities that were disabled since the setup. The position of a switch among
    # them may date back to the setup: Home Assistant reloads the entry some time
    # after the switch is enabled, and that setup reads it.
    once_disabled: set[str] = set()

    @callback
    def _async_follow_positions() -> None:
        """Take the positions of the latest snapshot, if one of them changed."""
        if (current := _positions(root.data)).items() <= positions.items():
            return
        resumed = {
            key for key, on in current.items() if on and positions.get(key) is False
        }
        positions.update(current)
        _async_report(hass, root, positions, once_disabled, resumed)

    @callback
    def _async_follow_registry(
        event: Event[er.EventEntityRegistryUpdatedData],
    ) -> None:
        """Take a change of the registered entities."""
        data = event.data
        if data["action"] == "update" and data["changes"].get("disabled_by"):
            once_disabled.add(data["entity_id"])
        _async_report(hass, root, positions, once_disabled)

    _async_report(hass, root, positions, once_disabled)
    entry.async_on_unload(root.async_add_listener(_async_follow_positions))
    entry.async_on_unload(
        hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            _async_follow_registry,
            event_filter=_async_concerned,
        )
    )
