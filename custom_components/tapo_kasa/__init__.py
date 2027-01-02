"""Tapo / Kasa integration for TP-Link cameras, doorbells, hubs and chimes.

The devices are driven on the local network only, through the client
package, a pure asyncio library without any Home Assistant import: it
identifies a device, logs in with the scheme the firmware asks for, reads
and writes its settings, and speaks the other services of a camera, its
media port, its ONVIF service and the ring announcements of the doorbells.
The HTTP session it uses is the shared one of Home Assistant, without
certificate verification since the devices sign their own certificates.

A config entry stands for one device reached directly. A hub shares its
connection with the devices paired with it, so its entry covers the hub
together with these devices, which it pairs and forgets while the entry
runs. A camera or a doorbell paired with a hub that has an entry of its own
is one device, owned by that entry once it has connected, which reaches it
directly with everything it offers, and linked to the hub while the hub
lists it, which keeps feeding what only its lists provide. The entry is
recognised by the link the device carries once it held it, then by the MAC
address the hub lists the device with or the identifier the device reported
at the login of the flow that added the entry, reauthenticated it or gave it
a new address, which stores it with the kind of the device. The hub owns the
device until that entry connects, while it is disabled, and while the hub
relays for a camera it cannot reach, and the coordinator of the hub follows
the config entries Home Assistant signals as they come, change and go, so
that the device changes hands without a reload.

The connection parameters selected when the device was identified are
stored in the entry, so a setup logs in at once; a device that announces
another login scheme after a firmware update, or refuses the stored one, is
identified again, once, and the new parameters are stored once the device
logged in with them, provided they are not weaker than the stored ones: the
identification works without credentials, so whatever answers in place of
the device could otherwise move the entry to a login scheme that hands it
the password, lower the login generation to the one that sends a
replayable form of it, or raise the stored scheme above the one the device
speaks, which every later setup would then refuse as weaker. Another
dialect or a weaker login scheme is refused, and a lower generation gives
way to the stored one. A device that still refuses the login after that, or
that only offers a weaker one, raises a repair issue with the steps that let
it in, at once when it turns the logins of local applications away, and
otherwise at the second such refusal since the last successful login, even
when other setup attempts failed in between, since a device that is starting
after a firmware update may not offer its new scheme yet. Its setup is tried
again later, without asking for credentials that are not known to be wrong.
The device reached directly must answer for the entry to be set up, and one
that stays unreachable for hours across the setup attempts raises the repair
issue of an unreachable device; a paired camera that sleeps does not hold
the setup back, and gets its entities when it answers, and a sub-GHz device
sends nothing during the setup, whatever their number. A device that takes
the login of the setup, then refuses the next one at the first read of the
device or of one paired with it, which log in on its connection, fails the
setup as well, which Home Assistant tries again with its backoff: a reload
would start from the parameters the setup has just connected with.

Each device has its own coordinator, that of a hub in the hub module, which
also follows the devices the hub lists, and any other in the coordinator
module. It publishes a snapshot of the reads the device answers, at the pace
its power source allows, and turns the failures of the client into translated
exceptions and repair issues. The coordinator of the device reached directly
reloads the entry once that device runs another firmware than the one its setup
read, since the components of a device are only read when it connects. It also
starts the media service the coordinators of the entry share: the media session
of each device, created on first use and left at unload, then refused. The
runtime data of the entry holds these coordinators with what runs beside them:
for a mains powered camera or doorbell whose entry has the camera account, the
relay of its video streams, the ONVIF access and the manager of its events, and
for a hub, the poller of the trigger logs of its children and the search of the
network for the cameras it lists.

A device that the TP-Link Smart Home integration of Home Assistant controls
as well is reported by a warning in the log: both integrations would share
the few sessions the device accepts. That integration is recognised by its
config entries, through the host of the device or its MAC address, the
unique id both integrations give their entries, and by the registry devices
it registers under the identifier of the device, which is how it knows a
camera it reaches through a hub, registered there without a MAC address.

The entry setup places the registry device of the device reached directly
once it has connected, with the identity it reports, before the first
refresh, which places the devices paired with it. A camera or a doorbell
the hub stops listing keeps its device, without entities and link, once
enough complete child lists say so, while a sub-GHz device leaves the
registry. A paired device can be deleted by hand, with its repair
issues, unless the hub lists it: while the hub entry is loaded, its
latest read of the list got the list in full and the list holds it, and
otherwise the device is linked to the hub; it comes back if a list read
in full holds it again. The device of an entry cannot be deleted on its
own, whichever entry owns it, and the refusal tells the user why and
what to do instead, with the name of the hub while a hub lists it.
Removing the entry of a camera or a doorbell a hub lists hands its
device back to the hub, with what the user set on it, and the setup of the
integration ends such a removal the same way, before any entry is set up,
when Home Assistant stopped before it stored it all. Once the entities
listen, the setup starts what runs beside the coordinators for the
lifetime of the entry: the subscription to the ONVIF events, held while
at least one binary sensor is enabled and feeding them, the repair issue
of the detection sensors left disabled while their detection is on, the
poller of the trigger logs of a hub, the synchronisation of the clock
when the option asks for it, the registration with the ring listener, a
single socket shared by every entry and closed when Home Assistant stops,
which feeds the event entities of the doorbells, and, for a hub, the
search of the networks Home Assistant reaches for the cameras it lists
without an entry of their own, which the discovery module offers for
setup. Each of them ends when the entry unloads.

The platforms describe their entities against the read catalogue of the
client and add them through the helper of the entity module, which creates
each entity when the device reports its value, including on the devices a
hub pairs later. The actions of the camera entities are registered once,
when the integration is set up, and the recordings of the memory cards are
offered by the media source, through an authenticated view that keeps
converted files in a cache. Removing an entry deletes its part of that
cache, and Home Assistant deletes its repair issues with it.
"""

from collections import Counter
from collections.abc import Mapping
from contextlib import suppress
from functools import partial
import logging
from typing import Final

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .client import (
    AUTOMATIC_PORTS,
    HUB_KINDS,
    TapoKasaCompatibilityError,
    TapoKasaConnection,
    TapoKasaConnectionError,
    TapoKasaCredentials,
    TapoKasaDevice,
    TapoKasaEncryption,
    TapoKasaError,
    TapoKasaLockoutError,
    TapoKasaOtherDeviceError,
    TapoKasaUnsupportedError,
    async_connect,
    async_probe,
    async_probe_spake,
    renewed_connection,
)
from .clock import async_start_clock
from .const import CHILD_REMOVAL_LISTS, CONF_CONNECTION, CONF_KIND, DOMAIN
from .coordinator import (
    TapoKasaConfigEntry,
    TapoKasaCoordinator,
    TapoKasaRuntimeData,
    entry_key,
)
from .disabled_sensors import (
    async_follow_disabled_sensors,
    async_leave_disabled_sensors,
)
from .discovery import TapoKasaCameraSearch, async_setup_discovery
from .events import TapoKasaEventManager, async_delete_issues, onvif_factory
from .failures import (
    TapoKasaTranslation,
    credentials_refused,
    error_translation,
    retry_delay,
    translation,
)
from .handover import (
    async_entry_entities,
    async_free_entities,
    async_inherit,
    async_unpairable,
)
from .hub import TapoKasaHubCoordinator, async_forget_children
from .hub_events import TapoKasaHubEvents
from .identity import mac_identifier
from .issues import (
    TapoKasaIssue,
    async_clear_device_issues,
    async_clear_issue,
    async_follow_reachability,
    async_raise_issue,
    async_raise_lockout_issue,
    entry_scope,
)
from .listing import (
    async_listing,
    async_listing_hub,
    async_other_lister,
    async_records,
    async_relayed,
)
from .media_view import async_remove_recordings
from .placement import async_apply_placement, async_place_root
from .products import (
    async_linking_entry,
    async_standing_entry,
    keyed_entries,
    linked_ids,
    shown_name,
)
from .record import TapoKasaRecord, async_load_record
from .relay import async_start_relay
from .rings import async_start_rings
from .roots import async_register_root, async_standing_coordinator, hub_name
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

# Platforms forwarded for every device, each adding the entities that apply.
_PLATFORMS: Final = (
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.CLIMATE,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SIREN,
    Platform.SWITCH,
    Platform.UPDATE,
)

# Domain of the TP-Link Smart Home integration of Home Assistant, which also
# discovers and controls cameras, hubs and doorbells of the Tapo range.
_TPLINK_DOMAIN: Final = "tplink"

# Repair issues of refused logins, which a successful login ends.
_LOGIN_ISSUES: Final = (
    TapoKasaIssue.LOGIN_SCHEME,
    TapoKasaIssue.THIRD_PARTY_COMPATIBILITY,
    TapoKasaIssue.DEVICE_LOCKED,
)

# Setup attempts since the last successful login whose identification ends
# with a login scheme the client cannot use, or a weaker one, before the
# repair issue of the login scheme is raised: a device that is starting after
# a firmware update may offer nothing usable at the first attempt and its new
# scheme at the next.
_SCHEME_FAILURES: Final = 2

# Key of the count of setup attempts since the last successful login whose
# identification failed so, by config entry id, in the data of Home
# Assistant, since an entry whose setup fails has no runtime data.
_SCHEME_REFUSALS: Final = HassKey[Counter[str]](f"{DOMAIN}_scheme_refusals")

# Seconds a setup waits at least before it logs in again to a device that
# refused the logins of local applications as the setup connected to it, so
# that its handshakes are spaced while the user changes the setting. The
# wait of Home Assistant, which doubles at each failed setup up to ten
# minutes, takes over once it is longer.
_COMPATIBILITY_RETRY: Final = 30

# The integration is set up from config entries only.
CONFIG_SCHEMA: Final = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up what the entries share, before Home Assistant sets any of them up.

    The actions are registered, the removals of entries a power cut left half
    stored are ended, and the enable of the entries is followed from then on.
    """
    async_setup_services(hass)
    await async_end_removals(hass)
    async_dispatcher_connect(
        hass, SIGNAL_CONFIG_ENTRY_CHANGED, partial(_async_before_enable, hass)
    )
    return True


@callback
def _async_before_enable(
    hass: HomeAssistant, change: ConfigEntryChange, entry: ConfigEntry
) -> None:
    """Enable the devices of an entry being enabled ahead of Home Assistant.

    Home Assistant signals the enable of an entry before it enables the
    devices of the entry, and would then reload every other entry whose
    entities those devices kept disabled.
    """
    if (
        change is ConfigEntryChange.UPDATED
        and entry.domain == DOMAIN
        and entry.state is ConfigEntryState.NOT_LOADED
    ):
        _async_enable_devices(hass, entry)


@callback
def _async_enable_devices(hass: HomeAssistant, entry: TapoKasaConfigEntry) -> None:
    """Enable the devices disabled with an entry that is enabled.

    They are when the entry is enabled, and stay so when Home Assistant
    stopped once it had stored the enable of the entry and before it stored
    that of its devices, which it never derives again. A device the user
    disabled stays disabled.
    """
    if entry.disabled_by is not None:
        return
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id):
        if device.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY:
            async_apply_placement(hass, device, {"disabled_by": None})


async def _async_connect(
    hass: HomeAssistant, entry: TapoKasaConfigEntry
) -> TapoKasaDevice:
    """Open the device of a config entry with its stored connection parameters.

    A device that announces another login scheme than the stored one, or
    refuses the stored one as it does while its Third-Party Compatibility
    setting is off, is identified again, and the device is opened with the
    parameters found, which are stored in the entry once it logged in with
    them: a transient or forged answer can give parameters that no login
    confirms, and the stored ones, against which the next identification is
    compared, stay those of the latest successful login. They keep the login
    generation known of the device when the identification announces a
    lower one, and are refused when they name another dialect or a weaker
    login scheme. A device that names the SPAKE2+ login, or turns the logins
    of local applications away, is asked for that login alone first, since
    its UDP announcement may still name the refused scheme; the full
    identification follows only when the device offers nothing or refuses
    that login as well, unless that login reports the setting, which
    settles the cause. A camera refuses its older login alike while the
    setting is not applied to it and once it only speaks the SPAKE2+ login,
    so the SPAKE2+ login is taken either way. While the setting is off, the
    camera takes the SPAKE2+ registration and refuses every proof as it
    refuses a wrong password, which starts the reauthentication, whose form
    names the setting: only a camera that refuses the registration itself
    reports the setting. A device that still refuses the login raises the
    repair issue of its cause: the setting of the Tapo app at once when the
    login reports it, and otherwise its login scheme, which covers
    parameters refused as weaker, once the identification failed so at an
    earlier setup attempt too, since the last successful login. A device of
    a family the client does not drive is not identified again.

    The parameters are stored at the login generation the device proved: a
    camera whose firmware was updated takes the secure login without being
    identified again. What a flow stored in the entry while the device was
    being opened, such as another address and its parameters, is left alone.

    The device opened must be the one of the entry, by its MAC address or by
    the identifier it reported at its login, before anything is stored: the
    network may have given its address to another device of the same account,
    whose state, actions and paired devices would become those of the entry.
    """
    data = entry.data
    session = async_get_clientsession(hass, verify_ssl=False)
    connect = partial(
        async_connect,
        session,
        credentials=TapoKasaCredentials(
            username=data[CONF_USERNAME], password=data[CONF_PASSWORD]
        ),
        removal_lists=CHILD_REMOVAL_LISTS,
    )
    known = TapoKasaConnection.from_dict(
        {**data[CONF_CONNECTION], CONF_HOST: (host := data[CONF_HOST])}
    )

    async def async_open(connection: TapoKasaConnection) -> TapoKasaDevice:
        """Open the device with some parameters, stored unless another one answers."""
        device = await connect(connection)
        if (
            mac_identifier(device.info.mac) != entry.unique_id
            and device.info.device_id != data[CONF_DEVICE_ID]
        ):
            await device.async_close()
            raise TapoKasaOtherDeviceError
        if entry.data is data:
            hass.config_entries.async_update_entry(
                entry,
                data={
                    **data,
                    CONF_CONNECTION: {
                        key: value
                        for key, value in device.connection.as_dict().items()
                        if key != CONF_HOST
                    },
                },
            )
        return device

    try:
        return await async_open(known)
    except (TapoKasaUnsupportedError, TapoKasaCompatibilityError) as err:
        if isinstance(err, TapoKasaUnsupportedError) and err.scheme is None:
            raise
        spake = known.encryption is not TapoKasaEncryption.TPAP and (
            isinstance(err, TapoKasaCompatibilityError)
            or err.scheme == TapoKasaEncryption.TPAP
        )
    _LOGGER.info(
        "Identifying %s again because it refuses its stored login scheme",
        entry.title,
    )
    port = None if known.port in AUTOMATIC_PORTS else known.port
    try:
        if (
            spake
            and (found := await async_probe_spake(session, known, port=port))
            is not None
        ):
            try:
                return await async_open(renewed_connection(known, found))
            except TapoKasaUnsupportedError:
                _LOGGER.info(
                    "%s refuses the SPAKE2+ login it offers, identifying it in full",
                    entry.title,
                )
        return await async_open(
            renewed_connection(
                known, (await async_probe(session, host, port=port)).connection
            )
        )
    except (TapoKasaUnsupportedError, TapoKasaCompatibilityError) as err:
        refusals = hass.data.setdefault(_SCHEME_REFUSALS, Counter())
        if not (compatibility := isinstance(err, TapoKasaCompatibilityError)):
            refusals[entry.entry_id] += 1
        if compatibility or refusals[entry.entry_id] >= _SCHEME_FAILURES:
            async_raise_issue(
                hass,
                TapoKasaIssue.THIRD_PARTY_COMPATIBILITY
                if compatibility
                else TapoKasaIssue.LOGIN_SCHEME,
                entry_id=entry.entry_id,
                identifier=entry.entry_id,
                name=entry.title,
            )
        raise


@callback
def _async_warn_shared_device(
    hass: HomeAssistant, entry: TapoKasaConfigEntry, device_id: str
) -> None:
    """Warn when the TP-Link Smart Home integration also controls the device.

    The device is recognised by its host or by its MAC address, the unique
    id both integrations give their entries, and by its identifier, under
    which that integration registers each device it controls, whichever of
    its entries owns it. A device paired with a hub of that integration is
    only known there by its identifier, since it is registered under the
    entry of the hub without a MAC address.
    """
    tplink = {
        other.entry_id: other
        for other in hass.config_entries.async_entries(
            _TPLINK_DOMAIN, include_ignore=False, include_disabled=False
        )
    }
    if any(
        other.data.get(CONF_HOST) == entry.data[CONF_HOST]
        or (entry.unique_id is not None and other.unique_id == entry.unique_id)
        for other in tplink.values()
    ) or any(
        device.config_entry_id in tplink
        for device in dr.async_get(hass).async_get_devices(
            identifiers={(_TPLINK_DOMAIN, device_id)}
        )
    ):
        _LOGGER.warning(
            "%s is also set up in the TP-Link Smart Home integration, with which "
            "it shares the few sessions of the device",
            entry.title,
        )


async def async_setup_entry(hass: HomeAssistant, entry: TapoKasaConfigEntry) -> None:
    """Set up the config entry of one device and of the devices paired with it.

    A camera that a hub relays while its entry cannot reach it answers
    through the hub: the setup waits, and its outage ends. A device that
    cannot be reached otherwise counts towards its outage, whose repair issue
    a device that keeps failing the setup for hours gets whatever its power
    source, which is not known before it answers: none of its entities works
    meanwhile.

    The coordinator of the root is made known to the other entries once the
    runtime data is set. The registry device of the device reached directly is
    placed then, with its identity, and never before: until its entry has
    connected, the device of a camera a hub lists stays with that hub, which
    feeds it. The coordinator follows the changes of the entries once its
    platforms are set up: Home Assistant signals that the entry is loaded as
    the setup ends, which catches up with a change made meanwhile.
    """
    key = entry_key(entry)
    _async_enable_devices(hass, entry)
    try:
        device = await _async_connect(hass, entry)
    except TapoKasaError as err:
        if (
            isinstance(err, TapoKasaConnectionError)
            and (
                hub := async_listing_hub(
                    hass, device_id=entry.data[CONF_DEVICE_ID], mac=key, relayed=True
                )
            )
            is not None
        ):
            async_follow_reachability(
                hass, None, entry_id=entry.entry_id, name=entry.title
            )
            raise ConfigEntryNotReady(
                **translation("relayed_by_hub", hub=hub_name(hass, hub))
            ) from err
        async_follow_reachability(hass, err, entry_id=entry.entry_id, name=entry.title)
        if isinstance(err, TapoKasaLockoutError):
            async_raise_lockout_issue(
                hass, err, entry_id=entry.entry_id, name=entry.title
            )
        if credentials_refused(err):
            raise ConfigEntryAuthFailed(**error_translation(err)) from err
        raise ConfigEntryNotReady(
            **error_translation(err),
            retry_after=_COMPATIBILITY_RETRY
            if isinstance(err, TapoKasaCompatibilityError)
            else retry_delay(err),
        ) from err
    entry.async_on_unload(device.async_close)
    async_follow_reachability(hass, None, entry_id=entry.entry_id, name=entry.title)
    hass.data.setdefault(_SCHEME_REFUSALS, Counter()).pop(entry.entry_id, None)
    for issue in _LOGIN_ISSUES:
        async_clear_issue(hass, issue, entry.entry_id)
    _async_warn_shared_device(hass, entry, device.info.device_id)

    # The cameras are asked for the source of their stream as they are added.
    relay = await async_start_relay(hass, entry, device.info)
    onvif = onvif_factory(hass, entry.data, device.info)
    root = (
        TapoKasaHubCoordinator(hass, entry, device, key=key)
        if device.info.kind in HUB_KINDS
        else TapoKasaCoordinator(
            hass, entry, device, key=key, relayed=partial(async_relayed, hass, entry)
        )
    )
    # A hub searches the network for the cameras it lists and polls the
    # trigger logs of its devices, which no other device does.
    search = (
        TapoKasaCameraSearch(hass, entry, root)
        if isinstance(root, TapoKasaHubCoordinator)
        else None
    )
    runtime = entry.runtime_data = TapoKasaRuntimeData(
        device=device,
        coordinators=root.coordinators,
        onvif=onvif,
        events=None if onvif is None else TapoKasaEventManager(hass, root, onvif),
        relay=relay,
        triggers=None if search is None else TapoKasaHubEvents(hass, entry, device),
        search=search,
    )
    async_register_root(root)
    # A media service requested after the unload is refused rather than
    # created, even when the entry never used one.
    entry.async_on_unload(root.media.async_close)
    if entry.disabled_by is None:
        root.async_placed(async_place_root(hass, entry, device.info))
    # The first refresh of the root adds the coordinators of the children.
    await root.async_config_entry_first_refresh()
    # Their refreshes follow one another since the children share the
    # connection of the hub. A camera that sleeps or is out of reach is read
    # later, and a sub-GHz device sends nothing before the setup returns.
    # The first refresh logs no failure and the later ones only log a change,
    # so a child that does not answer here is logged as unavailable once,
    # before the line Home Assistant logs when it answers again. A child logs
    # in on the connection of the hub, so a login refused there for its
    # scheme or as one of a local application is the hub's: it fails the
    # setup, as at the first refresh of the hub, and Home Assistant tries the
    # setup again with its backoff.
    for coordinator in [*runtime.coordinators.values()]:
        if coordinator is not root:
            try:
                await coordinator.async_config_entry_first_refresh()
            except ConfigEntryNotReady:
                if isinstance(
                    getattr(coordinator.last_exception, "__cause__", None),
                    TapoKasaUnsupportedError | TapoKasaCompatibilityError,
                ):
                    raise
                _LOGGER.info(
                    "%s is unavailable: %s",
                    coordinator.name,
                    coordinator.last_exception,
                )

    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)

    # What runs beside the coordinators starts once the entities listen to it,
    # as background tasks or registrations that end when the entry unloads.
    # The devices a hub relays for follow the entries that hold some of them,
    # which its refreshes check as well.
    if isinstance(root, TapoKasaHubCoordinator):
        entry.async_on_unload(
            async_dispatcher_connect(
                hass, SIGNAL_CONFIG_ENTRY_CHANGED, root.async_follow_entries
            )
        )
    if relay is not None:
        # A restart ends the lock a device puts on its video.
        entry.async_on_unload(root.async_listen_recovery(relay.end_pauses))
    if (events := runtime.events) is None:
        # A camera account the entry no longer has leaves no repair issue.
        async_delete_issues(hass, entry.entry_id)
        async_leave_disabled_sensors(hass, entry)
    else:
        events.async_start()
        async_follow_disabled_sensors(hass, entry, root)
    if (triggers := runtime.triggers) is not None:
        triggers.async_start()
        entry.async_on_unload(triggers.async_stop)
    async_start_clock(hass, entry)
    await async_start_rings(hass, entry)
    if search is not None:
        async_setup_discovery(hass, entry, search)


async def async_unload_entry(hass: HomeAssistant, entry: TapoKasaConfigEntry) -> None:
    """Unload a config entry.

    The connection of the device, its media sessions, the relay of its video
    streams and the registration with the ring listener are closed by the
    unload callbacks registered when they were opened, and the background
    tasks of the entry, the sessions of the relay, the events, the trigger
    logs, the search of the cameras of a hub, the clock and the reads planned
    after writes, are cancelled with it.
    """
    await hass.config_entries.async_unload_platforms_or_raise(entry, _PLATFORMS)


@callback
def _async_successor(
    hass: HomeAssistant,
    entry_id: str,
    device: dr.DeviceEntry,
    records: Mapping[str, TapoKasaRecord],
) -> TapoKasaConfigEntry | None:
    """Return the entry the device of a removed entry goes to, None for none.

    The hub the device is linked to comes first, then the own entry of its
    product, then a connected hub that left the device to the hub removed,
    unless the latest list it read in full misses the product, then one whose
    record holds the product while the registry knows no device of that hub: it
    was added again just before a power cut, and its link to the device was not
    stored. The record of any other hub tells nothing, since it keeps a product
    the hub let go.
    """
    if (linked := async_linking_entry(hass, device)) is not None:
        return linked[1]
    return (
        async_standing_entry(hass, entry_id, device)
        or async_other_lister(hass, entry_id, device, taking=True)
        or next(
            (
                other
                for key, other in keyed_entries(hass, entry_id).items()
                if (record := records.get(other.entry_id)) is not None
                and _root_device(hass, other) is None
                and not linked_ids(key, device).isdisjoint(record.products)
            ),
            None,
        )
    )


@callback
def _async_hand_over(
    hass: HomeAssistant, entry_id: str, records: Mapping[str, TapoKasaRecord]
) -> None:
    """Hand the devices of a removed entry over to the entries that stand for them.

    The device of a camera or a doorbell goes back to the hub that lists it,
    and one a hub owned in place of its own entry, disabled or unable to
    reach it, goes to that entry, whose key it carries from then on: nothing
    else may tell, once the hub is gone, that the two are one product. The
    device keeps its id, area, name and labels, and the new owner its
    entities on it. A device no other entry stands for leaves with the entry,
    which Home Assistant keeps as an orphan for a while. A move Home Assistant
    refuses, since the new owner has another device known the same way, is
    warned about and leaves the device to go with the entry.

    The hubs whose record is given get the entities the entry has on the
    devices they list, those a hub that relays for the device already owns
    included, and the other entities of the entry go with it.
    """
    holding = {entity.device_id for entity in async_entry_entities(hass, entry_id)}
    for device in [
        device
        for device in dr.async_get(hass).devices
        if device.config_entry_id == entry_id or device.id in holding
    ]:
        if (target := _async_successor(hass, entry_id, device, records)) is None:
            continue
        hub = target.data[CONF_KIND] in HUB_KINDS
        if hub and (record := records.get(target.entry_id)) is not None:
            async_inherit(hass, device, entry_id, record)
        if device.config_entry_id != entry_id:
            continue
        names = (
            shown_name(device),
            shown_name(_root_device(hass, target), target.title),
        )
        try:
            async_apply_placement(
                hass,
                device,
                {
                    "new_config_entry_id": target.entry_id,
                    "new_identifiers": device.identifiers
                    if hub
                    else device.identifiers | {(DOMAIN, entry_key(target))},
                },
            )
        except dr.DeviceCollisionError:
            _LOGGER.warning(
                "Could not hand %s back to %s, so its device leaves with its entry",
                *names,
            )
            continue
        _LOGGER.info(
            "Handing %s back to %s, which lists it"
            if hub
            else "Handing %s back to its own entry, %s",
            *names,
        )


async def async_end_removals(hass: HomeAssistant) -> None:
    """End the removals of entries that Home Assistant did not store in full.

    Home Assistant stores its registries some time after its config entries:
    a power cut in between brings the devices and the entities of an entry
    removed just before back at the next start. It then deletes such a device
    for good soon after that start, before a hub that answers late could take
    it, and leaves the entities on the device of another entry. Each of these
    removals is ended here as Home Assistant ends any other, before an entry
    is set up: the devices go to the entries that stand for them, and what is
    left goes with the entry.

    The hubs take over the entities they provide once they are connected, as
    their stored record tells, which holds what is left to sort out from then
    on. A record that cannot be read fails the setup of its hub, which tells
    it, and that hub gets the entities whatever it relays for. A disabled hub
    provides nothing, so it gets none.

    The device of a hub added again meanwhile goes with the entry removed, as
    at any removal, and so do the links of other devices to it. The new entry
    has the device back once it connects, then links those the hub lists. No
    device keeps the link to a hub that lists it no more, which one that never
    answers its lists in full would not clear.
    """
    registry, entities = dr.async_get(hass), er.async_get(hass)
    if not (
        gone := {
            *(
                device.config_entry_id
                for device in registry.devices
                # Those of another integration may have any number of parts.
                if any(identifier[0] == DOMAIN for identifier in device.identifiers)
            ),
            *(
                entity.config_entry_id
                for entity in entities.entities.values()
                if entity.platform == DOMAIN and entity.config_entry_id is not None
            ),
        }.difference(hass.config_entries.async_entry_ids())
    ):
        return
    records = {
        entry.entry_id: TapoKasaRecord(hass, entry, entry.title)
        for entry in hass.config_entries.async_entries(
            DOMAIN, include_ignore=False, include_disabled=False
        )
        if entry.data[CONF_KIND] in HUB_KINDS
    }
    for record in records.values():
        with suppress(ConfigEntryNotReady):
            await record.async_load()
    for entry_id in sorted(gone):
        _async_hand_over(hass, entry_id, records)
        for device in dr.async_entries_for_config_entry(registry, entry_id):
            async_free_entities(hass, device)
        registry.async_clear_config_entry(entry_id, DOMAIN)
        entities.async_clear_config_entry(entry_id)
    for record in records.values():
        await record.async_save()


async def async_remove_entry(hass: HomeAssistant, entry: TapoKasaConfigEntry) -> None:
    """Hand over the devices of a removed entry, drop its recordings and failures.

    The device of a camera or a doorbell another entry stands for goes to
    that entry before Home Assistant deletes the devices of the entry. The
    failures forgotten are its outage and its failed identifications,
    together with when the devices paired with its hub were registered and
    the record of the cameras and doorbells its hub lists. Its repair issues
    are linked to it, so Home Assistant deletes them. It then deletes the
    devices left to the entry, with what the entry has on them.
    """
    _async_hand_over(hass, entry.entry_id, async_records(hass))
    async_follow_reachability(hass, None, entry_id=entry.entry_id, name=entry.title)
    await async_forget_children(hass, entry)
    hass.data.setdefault(_SCHEME_REFUSALS, Counter()).pop(entry.entry_id, None)
    await async_remove_recordings(hass, entry)
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id):
        async_free_entities(hass, device)


@callback
def _root_device(
    hass: HomeAssistant, entry: TapoKasaConfigEntry
) -> dr.DeviceEntry | None:
    """Return the registry device an entry owns for the device it reaches directly."""
    return (
        None
        if entry.unique_id is None
        else dr.async_get(hass).async_get_device_by_identifier(
            (DOMAIN, entry.unique_id), entry.entry_id
        )
    )


@callback
def _root_refusal(
    hass: HomeAssistant, entry: TapoKasaConfigEntry, device_entry: dr.DeviceEntry
) -> TapoKasaTranslation:
    """Return the refusal of the deletion of the device an entry reaches directly.

    While a hub lists the device, as last known by its link, the refusal
    names the hub and tells to detach the device from it first.
    """
    device = shown_name(device_entry, entry.title)
    if (linked := async_linking_entry(hass, device_entry)) is None:
        return translation("remove_root_device", device=device)
    return translation(
        "remove_listed_root_device",
        device=device,
        hub=shown_name(linked[0], linked[1].title),
    )


async def _async_child_refusal(
    hass: HomeAssistant, entry: TapoKasaConfigEntry, device_entry: dr.DeviceEntry
) -> TapoKasaTranslation | None:
    """Return the refusal of the deletion of a device its hub lists, None for none.

    The coordinator of a loaded hub that stands for the device tells whether
    it lists it. Without one, as while a relay replaces the coordinator of
    the device, a loaded hub lists the cameras and doorbells its latest relay
    showed and its latest lists hold, and a hub not loaded the devices linked
    to it. A camera listed apart, as the record of the hub tells, is removed
    from the hub, a sub-GHz device is unpaired with its button or in the Tapo
    app, and a camera or a doorbell of the child list in the Tapo app.
    """
    if entry.state is ConfigEntryState.LOADED:
        if (coordinator := async_standing_coordinator(hass, device_entry)) is not None:
            return coordinator.removal_refusal(
                shown_name(device_entry, coordinator.name), hub_name(hass, entry)
            )
        listed = (
            listing := async_listing(hass, entry.entry_id)
        ) is not None and listing.lists(device_entry.id)
    else:
        listed = (
            root := _root_device(hass, entry)
        ) is not None and device_entry.via_device_id == root.id
    if not listed:
        return None
    record = await async_load_record(hass, entry.entry_id)
    products = {} if record is None else record["products"]
    return translation(
        "remove_listed_camera"
        if any(
            products[device_id]["apart"]
            for device_id in linked_ids(entry_key(entry), device_entry)
            if device_id in products
        )
        else "remove_paired_device"
        if async_unpairable(hass, device_entry)
        else "remove_paired_camera",
        device=shown_name(device_entry, entry.title),
        hub=shown_name(_root_device(hass, entry), entry.title),
    )


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: TapoKasaConfigEntry, device_entry: dr.AnyDeviceEntry
) -> bool:
    """Allow the deletion of a device the hub of the config entry does not list.

    Home Assistant asks the entry that owns the device only. The device of
    an entry stands for that entry, which is removed in its place, so it is
    always refused, with the name of the hub while a hub lists it as last
    known. A device the hub lists is refused: while the entry is loaded, as
    long as the latest read of its list on the hub got the list in full and
    the list holds it, and otherwise as long as it is linked to the hub.
    Unpairing it from the hub, which the button of a sub-GHz device does,
    lets it go. A device that stands for another entry of the integration,
    disabled or not, is refused, since its deletion would give that entry a
    new device, unless that entry has another one. So is a camera or a
    doorbell another hub lists, within reach or not, since that hub takes the
    device over. Any other device can be deleted, and its coordinator is let
    go with it, so that the device and its entities come back if a list read
    in full holds it again. The deletion is weighed again from the start once
    that coordinator left its media session, for the entry that owns the
    device then: the hub may list the device again meanwhile, or an entry of
    its own take it. The repair issues of every device deleted are deleted,
    whether a coordinator stood for it or not.

    A refusal raises a translated HomeAssistantError that tells the reason
    and what to do, with the names of the device and of its hub, which Home
    Assistant shows as it is rather than a refusal without a reason.
    """
    # The integration registers no child device.
    assert isinstance(device_entry, dr.DeviceEntry)
    if (
        entry.unique_id is not None
        and (DOMAIN, entry.unique_id) in device_entry.identifiers
    ):
        raise HomeAssistantError(**_root_refusal(hass, entry, device_entry))
    if (refusal := await _async_child_refusal(hass, entry, device_entry)) is not None:
        raise HomeAssistantError(**refusal)
    if (
        holder := async_standing_entry(hass, entry.entry_id, device_entry)
    ) is not None and all(
        device.id == device_entry.id
        for device in dr.async_get(hass).async_get_devices(
            identifiers={(DOMAIN, entry_key(holder))}
        )
    ):
        raise HomeAssistantError(
            **translation(
                "remove_root_device", device=shown_name(device_entry, holder.title)
            )
        )
    if (other := async_other_lister(hass, entry.entry_id, device_entry)) is not None:
        raise HomeAssistantError(
            **translation(
                "remove_listed_camera",
                device=shown_name(device_entry, entry.title),
                hub=hub_name(hass, other),
            )
        )
    if (
        coordinator := async_standing_coordinator(hass, device_entry)
    ) is not None and entry.state is ConfigEntryState.LOADED:
        await coordinator.async_forget()
        device = dr.async_get(hass).async_get(device_entry.id) or device_entry
        return await async_remove_config_entry_device(
            hass,
            hass.config_entries.async_get_known_entry(device.config_entry_id),
            device,
        )
    for device_id in linked_ids(entry_key(entry), device_entry):
        async_clear_device_issues(hass, entry_scope(entry.entry_id, device_id))
    async_free_entities(hass, device_entry)
    return True
