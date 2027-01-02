"""Doorbells of the tests: what they report, announce and show.

A hub of the tests pairs up to two doorbells, the porch one in place of the
camera of its fixture and the back door one, a copy of it.
"""

from copy import deepcopy
from datetime import timedelta
from typing import Any, Final

from homeassistant.components.event import ATTR_EVENT_TYPE, DoorbellEventType
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from .conftest import HUB_CAMERA_ID
from .fake_device import FakeDevice, FakeSelection
from .wire_ring import RingWire

# Rings of the doorbell reached directly and of the doorbells paired with
# the hub.
DOORBELL_EVENT: Final = "event.front_door_doorbell"
PORCH_EVENT: Final = "event.porch_doorbell"
BACK_DOOR_EVENT: Final = "event.back_door_doorbell"

# Fixture of the doorbell reached directly.
DOORBELL_FIXTURE: Final = "doorbell_d225"

# Identifier, MAC address and name of the second doorbell paired with the
# hub, all made up.
BACK_DOOR_ID: Final = "802D2F3325F8A1F69C83DD4972D9FF8BCE07D231"
BACK_DOOR_MAC: Final = "02:00:00:00:D2:31"
BACK_DOOR: Final = "Back door"

# Family and model a doorbell paired with a camera hub reports.
DOORBELL_MODEL: Final = {"device_type": "SMART.TAPODOORBELL", "device_model": "D230"}

# Family of the cameras, under which a hub lists a D230 of hardware 1.0 as well.
CAMERA_FAMILY: Final = "SMART.IPCAMERA"

# Child list and component list of a camera hub, each with the member that
# holds its entries.
HUB_LISTS: Final = (
    ("getChildDeviceList", "child_device_list"),
    ("getChildDeviceComponentList", "child_component_list"),
)

# Unix seconds of alarms later than any the fixtures report.
LATER: Final = 1766300000
LATEST: Final = LATER + 100

# Warning logged when the ring port cannot be opened.
PORT_WARNING: Final = (
    "Doorbell rings cannot be received on UDP port 20005, they may come late or"
    " be missed"
)

# Line logged when the rings are received again after the warning.
PORT_BACK: Final = "Doorbell rings are received again on UDP port 20005"

# Time before the registration is tried again.
RETRY: Final = timedelta(seconds=30)


def make_hybrid(device: FakeDevice, power_mode: str | None) -> None:
    """Make a fake doorbell a hybrid one, with a battery, in a power mode.

    A power mode of None leaves the mode out of the identity, as a doorbell
    that runs on its battery answers.
    """
    components = device.responses["getAppComponentList"]
    assert isinstance(components, dict)
    names = components["app_component"]["app_component_list"]
    if all(item["name"] != "battery" for item in names):
        names.append({"name": "battery", "version": 3})
    set_power_mode(device, power_mode)


def set_power_mode(device: FakeDevice, power_mode: str | None) -> None:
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


def pair_doorbells(hub: FakeDevice, count: int) -> None:
    """Pair a number of doorbells, at most two, with a hub.

    The camera paired with the hub becomes the porch doorbell, and the back
    door doorbell is the second one. Without any doorbell, the hub keeps its
    camera.
    """
    if count < 1:
        return
    listed = hub.responses["getChildDeviceList"]["child_device_list"]
    identity = hub.children[HUB_CAMERA_ID].responses["getDeviceInfo"]["device_info"][
        "basic_info"
    ]
    for item in (listed[0], identity):
        item.update(DOORBELL_MODEL)
    listed[0]["alias"] = identity["device_alias"] = "Porch"
    if count > 1:
        pair_back_door(hub)


def pair_back_door(hub: FakeDevice) -> None:
    """Pair the back door doorbell with a hub, before its setup or while it runs.

    It is a doorbell copy of the device first paired with the hub, with its
    own identifier, address and name.
    """
    back_door = deepcopy(hub.children[HUB_CAMERA_ID])
    back_door.responses["getDeviceInfo"]["device_info"]["basic_info"].update(
        DOORBELL_MODEL, dev_id=BACK_DOOR_ID, mac=BACK_DOOR_MAC, device_alias=BACK_DOOR
    )
    hub.children[BACK_DOOR_ID] = back_door
    listed, components = (
        hub.responses[response][member] for response, member in HUB_LISTS
    )
    for entries, changes in (
        (listed, DOORBELL_MODEL | {"mac": BACK_DOOR_MAC, "alias": BACK_DOOR}),
        (components, {}),
    ):
        entries.append(
            next(item for item in entries if item["device_id"] == HUB_CAMERA_ID)
            | changes
            | {"device_id": BACK_DOOR_ID}
        )


def unpair_porch(hub: FakeDevice) -> None:
    """Make a hub stop listing the device first paired with it, the porch doorbell."""
    for response, member in HUB_LISTS:
        hub.responses[response][member] = [
            item
            for item in hub.responses[response][member]
            if item["device_id"] != HUB_CAMERA_ID
        ]


def report_alarm(device: FakeDevice, time: Any, kind: Any = "ring") -> None:
    """Make a device report a last alarm, its other answers to the read unchanged."""
    device.set(
        "getLastAlarmInfo",
        FakeSelection(
            (
                {"system": {}},
                {
                    "system": {
                        "last_alarm_info": {
                            "last_alarm_type": kind,
                            "last_alarm_time": time,
                        }
                    }
                },
            ),
            ({}, device.responses["getLastAlarmInfo"]),
        ),
    )


def event_state(hass: HomeAssistant, entity_id: str) -> State:
    """Return the state of an entity, which must exist."""
    assert (state := hass.states.get(entity_id)) is not None
    return state


def rang_now(hass: HomeAssistant, entity_id: str) -> bool:
    """Tell whether an entity fired a ring at the current time."""
    state = event_state(hass, entity_id)
    return (
        state.state == dt_util.utcnow().isoformat(timespec="milliseconds")
        and state.attributes[ATTR_EVENT_TYPE] == DoorbellEventType.RING
    )


async def deliver_ring(hass: HomeAssistant, ring_port: RingWire, source: str) -> None:
    """Deliver a ring datagram and let what it starts run."""
    ring_port.ring(source)
    await hass.async_block_till_done(wait_background_tasks=True)
