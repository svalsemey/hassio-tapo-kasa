"""Repair issues of the Tapo / Kasa integration.

An issue tells the user about a problem of a device that the integration
cannot solve alone and that the user can act on: a device whose login
scheme the client cannot use, one that refuses the logins of local
applications until a setting of the Tapo app is turned on, a memory card or
a built-in disk that needs attention, logins suspended after too many failed
attempts, a device that stays unreachable for hours, and detections turned on
whose sensors were left disabled. Only the last one offers a fix flow, which
enables these sensors: the text of any other gives the steps. Each issue
disappears by itself once the problem is gone.

Each issue is identified by its key followed by what identifies the device
it concerns within its config entry, never by what identifies it in the
device registry, where its device may move from one entry to another: the
entry id for the device reached directly, the entry id and a digest of the
device identifier the hub lists it under for a device paired with a hub.
Home Assistant adds the ids of the issues to the diagnostics the user
shares, which hold no identifier of a device. Every issue is linked to its
config entry, so that it is hidden while the entry is disabled and Home
Assistant deletes it with the entry.

The functions of this module are the only place that creates and deletes
these issues: the entry setup, the coordinators and what follows the
disabled sensors call them with the device and the cause, and the issue
registry is never written elsewhere for them, except by the fix flow, which
ends or ignores the issue it was opened for. They also follow how long the
device reached directly of an entry has been out of reach, across the setup
attempts and the reloads of the entry, which is what tells an outage from a
reboot.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from hashlib import sha256
from typing import Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .client import TapoKasaConnectionError, TapoKasaError, TapoKasaLockoutError
from .const import DOMAIN
from .failures import lockout_minutes

# Data of an issue for its fix flow, as Home Assistant keeps them.
type TapoKasaIssueData = dict[str, str | int | float | None]


class TapoKasaIssue(StrEnum):
    """Repair issue, named by its translation key."""

    LOGIN_SCHEME = "login_scheme"
    THIRD_PARTY_COMPATIBILITY = "third_party_compatibility"
    SD_CARD = "sd_card"
    DEVICE_LOCKED = "device_locked"
    DEVICE_UNREACHABLE = "device_unreachable"
    DETECTION_SENSORS_DISABLED = "detection_sensors_disabled"


# Issues whose fix flow is in the repairs module.
FIXABLE_ISSUES: Final = frozenset({TapoKasaIssue.DETECTION_SENSORS_DISABLED})

# Issue -> its severity: an error while the integration cannot log in to the
# device at all, a warning while the device works but needs attention.
_SEVERITIES: Final = {
    TapoKasaIssue.LOGIN_SCHEME: ir.IssueSeverity.ERROR,
    TapoKasaIssue.THIRD_PARTY_COMPATIBILITY: ir.IssueSeverity.ERROR,
    TapoKasaIssue.SD_CARD: ir.IssueSeverity.WARNING,
    TapoKasaIssue.DEVICE_LOCKED: ir.IssueSeverity.ERROR,
    TapoKasaIssue.DEVICE_UNREACHABLE: ir.IssueSeverity.WARNING,
    TapoKasaIssue.DETECTION_SENSORS_DISABLED: ir.IssueSeverity.WARNING,
}

# Issue -> page that explains it further, for the issues whose steps happen
# in the Tapo app and depend on its version.
_LEARN_MORE: Final = {
    TapoKasaIssue.THIRD_PARTY_COMPATIBILITY: (
        "https://github.com/svalsemey/hassio-tapo-kasa#troubleshooting"
    ),
}

# Time a mains powered device reached directly must stay unreachable before
# its repair issue is raised: long enough for a reboot or a firmware update
# to pass without one. An outage whose latest failure dates back further
# starts over, since nothing tried the device in between.
_UNREACHABLE_AFTER: Final = timedelta(hours=2)


@dataclass(frozen=True, slots=True, kw_only=True)
class _TapoKasaOutage:
    """Failures in a row to reach the device reached directly of an entry."""

    # When the first and the latest of these failures happened.
    since: datetime
    latest: datetime


# Key of the outages in the data of Home Assistant, by config entry id. They
# are kept apart from the runtime data, which an entry whose setup fails has
# none of, so that an outage spans the setup attempts and the reloads of its
# entry.
_OUTAGES: Final = HassKey[dict[str, _TapoKasaOutage]](f"{DOMAIN}_outages")


def entry_scope(entry_id: str, device_id: str | None = None) -> str:
    """Return what identifies a device within its config entry.

    It identifies the repair issues of the device and its ring signals,
    never the device in the registry nor the unique ids of its entities: the
    entry alone for the device reached directly, without device identifier,
    and the entry followed by a digest of the identifier a hub lists a
    device under for a device paired with that hub. The identifier itself
    stays out of it, since Home Assistant adds the ids of the repair issues
    to the diagnostics the user shares.
    """
    return (
        entry_id
        if device_id is None
        else f"{entry_id}-{sha256(f'{entry_id}_{device_id}'.encode()).hexdigest()[:16]}"
    )


def issue_id(issue: TapoKasaIssue, identifier: str) -> str:
    """Return the id of an issue about a device, by what identifies it in its entry."""
    return f"{issue}_{identifier}"


@callback
def async_raise_issue(
    hass: HomeAssistant,
    issue: TapoKasaIssue,
    *,
    entry_id: str,
    identifier: str,
    name: str,
    data: TapoKasaIssueData | None = None,
    again: bool = False,
    **placeholders: str,
) -> None:
    """Create an issue about a device, or bring its placeholders up to date.

    The name is the one the text gives the device, and the data are those of
    the fix flow. An issue raised again replaces the previous one, so a
    placeholder that changed, such as the minutes of a suspension, shows its
    latest value. It stays ignored when the user ignored it, until it is
    deleted: again deletes it first, so that it is shown again.
    """
    if again:
        async_clear_issue(hass, issue, identifier)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id(issue, identifier),
        config_entry_id=entry_id,
        data=data,
        is_fixable=issue in FIXABLE_ISSUES,
        learn_more_url=_LEARN_MORE.get(issue),
        severity=_SEVERITIES[issue],
        translation_key=issue,
        translation_placeholders={"name": name, **placeholders},
    )


@callback
def async_clear_issue(
    hass: HomeAssistant, issue: TapoKasaIssue, identifier: str
) -> None:
    """Delete an issue about a device, if it exists."""
    ir.async_delete_issue(hass, DOMAIN, issue_id(issue, identifier))


@callback
def async_clear_device_issues(hass: HomeAssistant, identifier: str) -> None:
    """Delete every issue about a device, as it leaves its config entry."""
    for issue in TapoKasaIssue:
        async_clear_issue(hass, issue, identifier)


@callback
def async_raise_lockout_issue(
    hass: HomeAssistant, err: TapoKasaLockoutError, *, entry_id: str, name: str
) -> None:
    """Raise the repair issue of suspended logins, with the minutes they last.

    Logins are those of the device reached directly, whichever device of
    the entry the suspension was met through.
    """
    async_raise_issue(
        hass,
        TapoKasaIssue.DEVICE_LOCKED,
        entry_id=entry_id,
        identifier=entry_id,
        name=name,
        minutes=lockout_minutes(err),
    )


@callback
def async_follow_reachability(
    hass: HomeAssistant, err: TapoKasaError | None, *, entry_id: str, name: str
) -> None:
    """Follow whether the device reached directly of an entry answers.

    A failure to reach the device, met by a setup attempt or a refresh,
    extends its outage, and an outage that lasts raises the repair issue of
    an unreachable device. Any answer, a refusal included, ends the outage,
    and a success, given as None, deletes the issue as well. An outage whose
    latest failure dates back too far starts over: nothing tried the device
    in between, as while its entry was disabled.
    """
    outages = hass.data.setdefault(_OUTAGES, {})
    if not isinstance(err, TapoKasaConnectionError):
        outages.pop(entry_id, None)
        if err is None:
            async_clear_issue(hass, TapoKasaIssue.DEVICE_UNREACHABLE, entry_id)
        return
    now = dt_util.utcnow()
    outage = outages[entry_id] = _TapoKasaOutage(
        since=now
        if (previous := outages.get(entry_id)) is None
        or now - previous.latest > _UNREACHABLE_AFTER
        else previous.since,
        latest=now,
    )
    if now - outage.since >= _UNREACHABLE_AFTER:
        async_raise_issue(
            hass,
            TapoKasaIssue.DEVICE_UNREACHABLE,
            entry_id=entry_id,
            identifier=entry_id,
            name=name,
        )
