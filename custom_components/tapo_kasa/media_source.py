"""Media source of the recordings kept on the memory cards of the devices.

The media browser shows, under the name of the integration, one folder per
loaded config entry that holds a recording device. A camera or a doorbell
reached directly lists its days at once; a hub lists the cameras paired with
it, each with its own days, but for a camera that has an entry of its own,
which is browsed under that entry only. A day of the device lists its
recordings, each titled by its start and end in the local time of Home
Assistant, computed from the Unix times the device gives for it, and the newest
days and recordings come first. The days of a camera paired with a hub are
searched a part at a time: when older ones are left to search, the last folder
goes on from there. A detection recording shows the image the device keeps for
it: the browser fetches it from the authenticated view of the recordings, so
that the listing itself never waits for an image.

Identifiers are made of identifiers only, separated by slashes: the config
entry, the registry id of the device, the day of the device as eight digits,
then the start and the end of the recording as Unix times. A dash before the
day names the days up to it instead of its recordings. The registry id stands
for the device so that no identifier of the device itself reaches the state of
a media player that plays a recording. The identifiers are matched as a whole
against strict patterns, and the entry and the device they name are looked up
among the loaded config entries and the device registry before anything is
read.

Listing reads the device over its control channel, through the view of the
recordings, which takes turns with the downloads and thumbnails it serves
for the same device, and the recordings helper of the media service the
config entry shares, which keeps the playback client identifier of the
device. Playing a recording resolves to the relative URL of the view of the
recordings, which Home Assistant signs for the player; the view downloads,
converts and caches the recording on demand. A recording that may still be
written, judged as the view judges it with the offset of the device clock,
is not resolved, and a device without memory card, without playback service
or without any recording gives a translated error instead of an empty
listing.
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date
import re
from typing import Final, override

from homeassistant.components.media_player import BrowseError, MediaClass, MediaType
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .client import TapoKasaError, TapoKasaRecording, TapoKasaUnsupportedError
from .const import DOMAIN
from .coordinator import TapoKasaConfigEntry, TapoKasaCoordinator
from .failures import error_translation
from .media_view import (
    DAY_PATTERN,
    DEVICE_ID_PATTERN,
    ENTRY_ID_PATTERN,
    TIME_PATTERN,
    TapoKasaRecordingFormat,
    TapoKasaRecordingKey,
    TapoKasaRecordingView,
    has_recordings,
    has_thumbnail,
    loaded_entry,
    locate_device,
    parse_day,
    recording_device,
    recording_key,
)
from .products import shown_name

# Identifier of a node below the root: a config entry, optionally followed
# by a device, a day of the device and the start and end of a recording, or
# by a device and the last of the days to list.
_IDENTIFIER: Final = re.compile(
    rf"(?P<entry_id>{ENTRY_ID_PATTERN})"
    rf"(?:/(?P<device_id>{DEVICE_ID_PATTERN})"
    rf"(?:/(?P<day>{DAY_PATTERN})"
    rf"(?:/(?P<start>{TIME_PATTERN})/(?P<end>{TIME_PATTERN}))?"
    rf"|/-(?P<last>{DAY_PATTERN}))?)?"
)


async def async_get_media_source(hass: HomeAssistant) -> TapoKasaMediaSource:
    """Set up the media source and the view that serves its recordings."""
    hass.http.register_view(view := TapoKasaRecordingView(hass))
    return TapoKasaMediaSource(hass, view)


def _identifier(*parts: object) -> str:
    """Return the identifier of a node from its parts, those that are None left out."""
    return "/".join(str(part) for part in parts if part is not None)


def _older_part(last: date) -> str:
    """Return the part of an identifier that names the days up to a day."""
    return f"-{last:%Y%m%d}"


def _older_title(last: date) -> str:
    """Return the title of the days up to a day.

    It is made of a date alone, as a folder of the media browser has no
    translation.
    """
    return f"… - {last.isoformat()}"


def _directory(
    identifier: str | None,
    title: str,
    children: Iterable[BrowseMediaSource],
    *,
    children_class: MediaClass = MediaClass.DIRECTORY,
) -> BrowseMediaSource:
    """Return a folder of the media browser."""
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=identifier,
        media_class=MediaClass.DIRECTORY,
        media_content_type=MediaType.PLAYLIST,
        title=title,
        can_play=False,
        can_expand=True,
        children=list(children),
        children_media_class=children_class,
    )


def _recording_node(
    key: TapoKasaRecordingKey, recording: TapoKasaRecording
) -> BrowseMediaSource:
    """Return the playable node of a recording, with its thumbnail when it has one."""
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=_identifier(
            key.entry_id, key.device_id, f"{key.day:%Y%m%d}", key.start, key.end
        ),
        media_class=MediaClass.VIDEO,
        media_content_type=TapoKasaRecordingFormat.VIDEO.content_type,
        title=" - ".join(
            f"{dt_util.as_local(instant):%H:%M:%S}"
            for instant in (recording.start, recording.end)
        ),
        can_play=True,
        can_expand=False,
        thumbnail=key.url(TapoKasaRecordingFormat.THUMBNAIL)
        if has_thumbnail(recording)
        else None,
    )


@contextmanager
def _browse_failures() -> Iterator[None]:
    """Turn a failure to list recordings into a translated BrowseError."""
    try:
        yield
    except TapoKasaUnsupportedError as err:
        raise BrowseError(
            translation_domain=DOMAIN, translation_key="recordings_unsupported"
        ) from err
    except TapoKasaError as err:
        raise BrowseError(**error_translation(err)) from err
    except HomeAssistantError as err:
        raise BrowseError(
            translation_domain=err.translation_domain,
            translation_key=err.translation_key,
            translation_placeholders=err.translation_placeholders,
        ) from err


def _failure(error: type[HomeAssistantError], key: str) -> HomeAssistantError:
    """Return a translated error of the media source."""
    return error(translation_domain=DOMAIN, translation_key=key)


def _title(coordinator: TapoKasaCoordinator) -> str:
    """Return the name of the folder of a device, the one its registry device shows.

    A device without a registry device shows the name it reports.
    """
    return shown_name(coordinator.async_device_entry(), coordinator.device.info.name)


class TapoKasaMediaSource(MediaSource):
    """Recordings of the memory cards of the Tapo / Kasa devices."""

    name = "Tapo / Kasa"

    def __init__(self, hass: HomeAssistant, view: TapoKasaRecordingView) -> None:
        """Initialize the media source, which lists the devices through the view."""
        super().__init__(DOMAIN)
        self.hass = hass
        self._view = view

    @override
    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """Resolve a recording to the URL of the view that serves it as MP4."""
        if (
            # The identifier of the media source itself is None, whatever its type says.
            (match := _IDENTIFIER.fullmatch(item.identifier or "")) is None
            or match["end"] is None
            or (key := recording_key(*match.groups()[:-1])) is None
        ):
            raise _failure(Unresolvable, "recordings_invalid_identifier")
        if (located := locate_device(self.hass, key.entry_id, key.device_id)) is None:
            raise _failure(Unresolvable, "recordings_unavailable")
        if await self._view.async_in_progress(*located, key.end):
            raise _failure(Unresolvable, "recordings_in_progress")
        return PlayMedia(
            key.url(TapoKasaRecordingFormat.VIDEO),
            TapoKasaRecordingFormat.VIDEO.content_type,
        )

    @override
    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        """Browse the config entries, their devices, days and recordings."""
        if not item.identifier:
            return _directory(
                None,
                self.name or DOMAIN,
                (
                    _directory(entry.entry_id, entry.title, ())
                    for entry in self.hass.config_entries.async_loaded_entries(DOMAIN)
                    if any(
                        recording_device(entry, coordinator) is not None
                        for coordinator in entry.runtime_data.coordinators.values()
                    )
                ),
            )
        if (match := _IDENTIFIER.fullmatch(item.identifier)) is None:
            raise _failure(BrowseError, "recordings_invalid_identifier")
        entry_id, device_id, day, start, end, last = match.groups()
        if device_id is None:
            if (entry := loaded_entry(self.hass, entry_id)) is None:
                raise _failure(BrowseError, "recordings_unavailable")
            return await self._async_browse_entry(entry)
        if (located := locate_device(self.hass, entry_id, device_id)) is None:
            raise _failure(BrowseError, "recordings_unavailable")
        if (named := day or last) is None:
            return await self._async_browse_days(
                *located, device_id, _title(located[1])
            )
        if (parsed := parse_day(named)) is None or (
            end is not None and recording_key(*match.groups()[:-1]) is None
        ):
            raise _failure(BrowseError, "recordings_invalid_identifier")
        if day is None:
            return await self._async_browse_days(
                *located, device_id, _older_title(parsed), parsed
            )
        return await self._async_browse_day(
            *located, device_id, parsed, None if end is None else (int(start), int(end))
        )

    async def _async_browse_entry(
        self, entry: TapoKasaConfigEntry
    ) -> BrowseMediaSource:
        """List the days of the device of an entry, or the cameras paired with a hub.

        A device missing from the device registry is left out, since it has
        no identifier to be browsed by, and so is a camera another entry
        owns, or whose registry device another entry holds while it moves:
        its recordings are browsed under the entry that owns it.
        """
        root, *children = entry.runtime_data.coordinators.values()
        if has_recordings(root.device.info):
            if (device := recording_device(entry, root)) is None:
                raise _failure(BrowseError, "recordings_unavailable")
            return await self._async_browse_days(entry, root, device.id, entry.title)
        return _directory(
            entry.entry_id,
            entry.title,
            (
                _directory(
                    _identifier(entry.entry_id, device.id),
                    _title(child),
                    (),
                )
                for child in children
                if (device := recording_device(entry, child)) is not None
            ),
        )

    async def _async_browse_days(
        self,
        entry: TapoKasaConfigEntry,
        coordinator: TapoKasaCoordinator,
        device_id: str,
        title: str,
        last: date | None = None,
    ) -> BrowseMediaSource:
        """List the days of a device that have recordings, the newest first.

        The days go up to the last one given, the present one by default, and
        a folder of the days left to search follows them. The device is named
        by its device registry id in the identifiers. A hub that was searched
        for long just before answers as if it held nothing, which the errors
        of a camera paired with it tell.
        """
        with _browse_failures():
            found = await self._view.async_days(entry, coordinator, last)
        folders = [
            (f"{day:%Y%m%d}", day.isoformat(), MediaClass.VIDEO)
            for day in reversed(found.days)
        ]
        if (older := found.older) is not None:
            folders.append(
                (_older_part(older), _older_title(older), MediaClass.DIRECTORY)
            )
        if not folders:
            raise _failure(
                BrowseError,
                "recordings_none"
                if coordinator.device.info.parent_id is None
                else "recordings_none_found"
                if last is None
                else "recordings_none_older",
            )
        return _directory(
            _identifier(entry.entry_id, device_id, last and _older_part(last)),
            title,
            (
                _directory(
                    _identifier(entry.entry_id, device_id, part),
                    name,
                    (),
                    children_class=content,
                )
                for part, name, content in folders
            ),
        )

    async def _async_browse_day(
        self,
        entry: TapoKasaConfigEntry,
        coordinator: TapoKasaCoordinator,
        device_id: str,
        day: date,
        span: tuple[int, int] | None,
    ) -> BrowseMediaSource:
        """List the recordings of a day, the newest first, or show the one of a span.

        The device is named by its device registry id in the identifiers. A
        span the device does not list for the day raises a BrowseError.
        """
        with _browse_failures():
            recordings = await self._view.async_recordings(entry, coordinator, day)
        nodes = {
            recording.span: _recording_node(
                TapoKasaRecordingKey(
                    entry_id=entry.entry_id,
                    device_id=device_id,
                    day=day,
                    start=recording.span[0],
                    end=recording.span[1],
                ),
                recording,
            )
            for recording in reversed(recordings)
        }
        if span is None:
            return _directory(
                _identifier(entry.entry_id, device_id, f"{day:%Y%m%d}"),
                day.isoformat(),
                nodes.values(),
                children_class=MediaClass.VIDEO,
            )
        if (node := nodes.get(span)) is None:
            raise _failure(BrowseError, "recordings_unknown")
        return node
