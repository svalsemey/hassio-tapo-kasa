"""Record of the cameras and doorbells a hub lists.

The entry of a hub keeps a record of the cameras and doorbells its hub lists in
the storage of Home Assistant: the key each one got when the hub first listed
it, on which its registry device and the unique ids of its entities are built,
and whether the hub lists it apart from its child list, so that one the hub
stopped listing while Home Assistant was stopped is known as such after a
restart.

The record also holds the keys of the products whose registry entities the hub
still has to sort out, since something else provided them until then: a sweep
removes those nothing provides once the product was read, which may come in a
later setup or run. Home Assistant stores its registries later than the record,
so a power cut may bring the entities just removed back: the stored record
keeps their keys until then. The data of Home Assistant holds the keys left to
sort out as well, since another entry may give its entities to a hub that is
not connected.

One storage object serves every setup of an entry, so that its writes keep
their order across reloads. A record that cannot be read fails the setup of the
hub rather than being read as no record, which could give its cameras and
doorbells other keys, and one that cannot be written leaves the hub working:
the next relay writes it again. The record goes with the entry.
"""

import logging
from typing import Final, TypedDict

from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.registry import SAVE_DELAY, SAVE_DELAY_LONG
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .coordinator import TapoKasaConfigEntry
from .failures import translation

_LOGGER = logging.getLogger(__name__)


class TapoKasaProductRecord(TypedDict):
    """What a hub records of a camera or doorbell it lists."""

    # Product key chosen when the hub first listed it.
    key: str
    # Whether the hub last listed it apart from its child list.
    apart: bool


class TapoKasaHubRecord(TypedDict):
    """What a hub records of the cameras and doorbells it lists, by device id."""

    products: dict[str, TapoKasaProductRecord]
    # Keys of the products of which the hub entry still holds entities that
    # something else provided: they leave once the product was read, which may
    # take the camera hours, so in a later setup or run. A key stays until Home
    # Assistant stored that they left.
    inherited: list[str]


# Key in the data of Home Assistant of the storage of the record each hub
# entry keeps of the cameras and doorbells its hub lists, by config entry id:
# one storage object serves every setup of the entry, so that its writes keep
# their order across reloads.
_RECORDS: Final = HassKey[dict[str, Store[TapoKasaHubRecord]]](f"{DOMAIN}_records")

# Version of the record of a hub in the storage of Home Assistant.
_RECORD_VERSION: Final = 1

# Seconds after which Home Assistant, once it runs, has stored a change of its
# registries: the longest it puts a change made while it starts off, and one
# made since.
_REGISTRIES_STORED: Final = SAVE_DELAY_LONG + SAVE_DELAY

# Key in the data of Home Assistant of the keys of the products whose entities
# each hub entry still holds from an earlier provider, by config entry id. They
# are kept apart from the runtime data: another entry gives its entities to a
# hub that connects, unloads or fails its setup as well, which only takes them
# over once it is set up again.
_INHERITED: Final = HassKey[dict[str, set[str]]](f"{DOMAIN}_inherited")


@callback
def _hub_record(hass: HomeAssistant, entry_id: str) -> Store[TapoKasaHubRecord]:
    """Return the storage of the record of a hub entry.

    It is created on first use and shared by every setup of the entry.
    """
    records = hass.data.setdefault(_RECORDS, {})
    if (record := records.get(entry_id)) is None:
        record = records[entry_id] = Store(
            hass, _RECORD_VERSION, f"{DOMAIN}.{entry_id}"
        )
    return record


async def async_load_record(
    hass: HomeAssistant, entry_id: str
) -> TapoKasaHubRecord | None:
    """Return the record of a hub entry as stored, None when it has none.

    A file Home Assistant cannot read, one of a later version of the record
    included, fails loudly rather than being read as no record, which could
    give the cameras and doorbells of the hub other keys. It is left as it
    is, for a later try that may read it.
    """
    try:
        return await _hub_record(hass, entry_id).async_load()
    except HomeAssistantError as err:
        raise ConfigEntryNotReady(**translation("record_unreadable")) from err


@callback
def async_inherited(hass: HomeAssistant, entry_id: str) -> set[str]:
    """Return the keys of the products whose entities a hub entry has to sort out."""
    return hass.data.setdefault(_INHERITED, {}).setdefault(entry_id, set())


async def async_remove_record(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the record of a hub entry and the keys of the products left to sweep.

    Both outlive the setups of the entry, so they go only once it is removed.
    """
    hass.data.get(_INHERITED, {}).pop(entry_id, None)
    await _hub_record(hass, entry_id).async_remove()
    del hass.data[_RECORDS][entry_id]


class TapoKasaRecord:
    """Record a hub entry keeps of the cameras and doorbells its hub lists."""

    def __init__(
        self, hass: HomeAssistant, entry: TapoKasaConfigEntry, name: str
    ) -> None:
        """Start without any product, before the stored record is read.

        The name is the one the logs give the hub.
        """
        self.hass = hass
        self.entry = entry
        self._name = name
        # The cameras and doorbells the hub lists, by device id, as brought in
        # line.
        self.products: dict[str, TapoKasaProductRecord] = {}
        # The keys of the children whose registry entities may come from an
        # earlier coordinator or another entry, which provided others, kept
        # through the setups of the entry and recorded until the sweep is done
        # with them.
        self.inherited = async_inherited(hass, entry.entry_id)
        # When the sweep was done with each of the others in this setup, by the
        # clock of the event loop: they are recorded until Home Assistant
        # stored what it did.
        self._done: dict[str, float] = {}
        # The whole record as last read or written, whether the stored one was
        # read, and whether the latest write failed.
        self._saved = TapoKasaHubRecord(products={}, inherited=[])
        self._read = False
        self._unsaved = False

    @property
    def removed(self) -> bool:
        """Tell whether the entry was removed, which a refresh or relay may outlive."""
        return (
            self.hass.config_entries.async_get_entry(self.entry.entry_id)
            is not self.entry
        )

    @property
    def swept(self) -> bool:
        """Tell whether the record as stored holds the keys it has to hold now."""
        return self._record()["inherited"] == self._saved["inherited"]

    async def async_load(self) -> None:
        """Read the record an earlier run of the entry may have written.

        One that cannot be read fails the setup, which Home Assistant tries
        again.
        """
        record = await async_load_record(self.hass, self.entry.entry_id)
        self._read = True
        if record is None:
            return
        self._saved = record
        self.products = dict(record["products"])
        self.inherited.update(record["inherited"])

    @callback
    def async_done(self, key: str) -> None:
        """Note that the sweep is done with the entities of a product.

        Home Assistant stores its registries some time after they changed: a
        start that finds them as they were before, as after a power cut, has
        the entities back, which the sweep removes again as long as the stored
        record holds their key. Any other setup of the entry that finds the key
        there, as after a reload or a stop in that time, however long the stop,
        sweeps the product once more too, by what is provided then: an entity
        whose value the device gave before and gives no more, its read answered
        without it or refused until the client gives it up, leaves as well.
        While Home Assistant starts, any later change puts the write of the
        registries off, so nothing is done with before it runs.
        """
        if self.hass.state is CoreState.running:
            self.inherited.discard(key)
            self._done[key] = self.hass.loop.time()

    def _record(self) -> TapoKasaHubRecord:
        """Return the record as it stands, to be stored."""
        stored = self.hass.loop.time() - _REGISTRIES_STORED
        return TapoKasaHubRecord(
            products=dict(self.products),
            inherited=sorted(
                self.inherited.union(
                    key for key, done in self._done.items() if done > stored
                )
            ),
        )

    async def async_save(self) -> None:
        """Write the record, when it changed.

        What changes while it is written is written next.

        A write that fails leaves the hub working: it is logged once and
        tried again at the next relay. Home Assistant raises the error of a
        write from 2027.1 on, and only logs it before, so the record is read
        back: one that a later relay changed meanwhile is left to that relay.
        Nothing is written for an entry removed meanwhile, whose record is
        gone, nor in place of a stored record that could not be read.
        """
        while (
            self._read
            and (record := self._record()) != self._saved
            and not self.removed
        ):
            store = _hub_record(self.hass, self.entry.entry_id)
            failure: HomeAssistantError | str | None = None
            try:
                await store.async_save(record)
                if await store.async_load() != record:
                    failure = "it does not read back as it was written"
            except HomeAssistantError as err:
                failure = err
            if failure is not None:
                if not (self.removed or self._unsaved) and self._record() == record:
                    self._unsaved = True
                    _LOGGER.error(
                        "Could not store which cameras and doorbells %s lists, "
                        "which is tried again at its next refresh: %s",
                        self._name,
                        failure,
                    )
                return
            self._saved, self._unsaved = record, False
