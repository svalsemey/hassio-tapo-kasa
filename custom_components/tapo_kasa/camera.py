"""Camera platform of the Tapo / Kasa integration.

A mains powered camera or doorbell whose config entry holds a camera account
serves its video over RTSP, under that account. It gets one camera entity
per stream it serves: the high definition stream of its main lens, which is
the main entity of the device, the standard definition one, and the same two
for the second lens of a dual-lens camera. A device serves a few viewers at a
time, while the frontend plays a camera with the stream integration and with a
WebRTC provider at once, so nothing but the relay of the entry connects to the
device: the cameras give the local addresses of the relay, whose readers share
one session with the device for each stream. The relay serves a stream at two
addresses. The one a camera gives as its source is for whatever plays the
stream, such as a WebRTC provider, and has the sound. The other is for the
stream integration alone, which makes the HLS video, the recordings and the
stills of a stream: it has the pictures only, dated the way the segments of
that integration need, and begins with what completes the first segment at
once, except for a recording, which begins with what the camera films.

A stream ends with its entity, so that an entry set up again finds the place on
the device free: the stream of the stream integration is stopped, then the
relay hangs up on the readers left and refuses the stream until the camera
gives its address again. Whoever asks for the stream meanwhile waits for that
end, since the relay would hang up on it as well.

A device without a camera account serves no stream: a battery powered
camera, a camera paired with a hub, or a mains camera configured without
one. It gets a single camera entity that shows stills.

Stills come from the media service of the device, which its coordinator
gives and which takes them with the main lens. A streaming entity falls back
on a still of its stream when the media service does not answer, and the
entities of the second lens always take their stills from their stream. A
still is taken by a task of the config entry, so that a request that stops
waiting for it does not cut the exchange with the device short; a request
made while a still is being taken waits for that one instead of asking for
another. A camera that has something else to show, the still of its stream
or its latest still, waits for the device a few seconds only, since the
media service may be busy with a recording being downloaded. A battery
powered device is asked for a still no more often than it is read, the
latest still standing in between, since every still wakes it up, and a
device that failed to take one is not asked again for a while. A streaming
entity whose device failed to deliver a still in time several times in a row
takes its stills from its stream for an hour, then asks the device again:
some firmware never answers in time, which would hold every request for the
whole wait. A request that gets no still fails and tells why, with the trouble
the relay has with the stream if there is one: the snapshot action would
otherwise go on as if it had written one. It fails just before Home Assistant
would give the still up with an error that tells nothing. The MJPEG view of a
camera shows its stills one after the other. It goes on after a missing still,
and ends when none comes for a while, as well as after a quarter of an hour for
a camera that streams, since a browser may keep the view of a closed page open,
which would keep a place on the device for ever.

While another device answers at the address of the entry, the camera gives
neither stream nor still: that device may take the same accounts, and what it
films would show under the name of this one. The stream being played is
stopped and forgotten with the pictures it holds, and the camera supports no
stream meanwhile.

The camera is on while privacy mode leaves its lens unmasked, and switching
the camera on or off switches privacy mode. Motion detection is the setting
of the device. Both are written the way the switches of the same settings
write them, and read with the reads of those switches, which the camera
listens to besides its own, so that the device is asked for them while the
camera is enabled, whatever other entity of the settings is disabled. The
camera entities also carry the actions of the integration, whose requests
the services module builds.
"""

import asyncio
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import timedelta
import logging
from math import inf
from typing import Any, Final, override

from aiohttp import web

from homeassistant.components.camera import (
    Camera,
    CameraEntityDescription,
    CameraEntityFeature,
    DynamicStreamSettings,
    async_get_still_stream,
    get_dynamic_camera_stream_settings,
)
from homeassistant.components.stream import (
    CONF_RTSP_TRANSPORT,
    HLS_PROVIDER,
    Stream,
    create_stream,
)
from homeassistant.components.stream.const import RECORDER_PROVIDER
from homeassistant.components.stream.core import StreamOutput
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .client import (
    TapoKasaAuthError,
    TapoKasaError,
    TapoKasaRelayOutlet,
    TapoKasaSnapshot,
    TapoKasaStream,
    catalog,
)
from .const import BATTERY_UPDATE_INTERVAL, CONF_STREAM_USERNAME, DOMAIN, MANUFACTURER
from .coordinator import TapoKasaConfigEntry, TapoKasaCoordinator
from .entity import (
    TapoKasaEntity,
    TapoKasaEntityDescription,
    async_track_entities,
    is_root,
    main_lens,
    privacy_off,
    secondary_lenses,
)
from .failures import error_translation
from .media import TapoKasaDeviceMedia
from .services import (
    async_record_plan_request,
    delete_preset_request,
    save_preset_request,
)
from .switch import SWITCHES, TapoKasaSwitchEntityDescription

_LOGGER = logging.getLogger(__name__)

# Privacy mode, motion detection and the actions are written through the
# single connection of a device, one at a time.
PARALLEL_UPDATES = 1

# Keys of the switch descriptions whose settings the camera shows and writes.
_PRIVACY_MODE: Final = "privacy_mode"
_MOTION_DETECTION: Final = "motion_detection"

# Reads of those settings, which the camera listens to besides its own read:
# a read that answered once is only sent again while an enabled entity
# listens to it, and the camera shows both settings.
_SETTING_READS: Final = frozenset(
    description.query
    for description in SWITCHES
    if description.key in {_PRIVACY_MODE, _MOTION_DETECTION}
)

# Shortest time between two stills of a battery powered device. Each still
# wakes the device up, while the frontend asks a shown camera for a still
# every few seconds: the stills are kept to the pace at which the device is
# read, which is the one its battery is sized for.
_BATTERY_STILL_INTERVAL: Final = BATTERY_UPDATE_INTERVAL

# Shortest time between two stills of a mains powered device: none, a still
# being taken is the only one asked for at a time.
_MAINS_STILL_INTERVAL: Final = timedelta(0)

# Shortest time before a device that failed to take a still is asked again.
# The frontend asks a shown camera for a still every few seconds, each of
# which would otherwise log in to the media service again, even with a
# password the device refuses.
_STILL_RETRY: Final = timedelta(minutes=1)

# Seconds a camera that has something else to show waits for a still of the
# device. Home Assistant gives a still ten seconds, which leaves the stream
# most of them, while a still of the device waits behind any other use of
# its media service, such as a recording being downloaded.
_STILL_WAIT: Final = 4

# Seconds a request for a still is given in all, the wait for the device
# included. Home Assistant gives a still up after ten seconds with an error of
# its own, which hides the reason.
_PICTURE_WAIT: Final = 9

# Seconds the end of a stream is waited for. A stream ends at its next packet:
# one that gets none any more, or that is still being opened, holds its end
# until it gives up, several seconds later. The relay then hangs up on it.
_STREAM_END_WAIT: Final = 5

# Seconds the MJPEG view of a camera goes on without a still, long enough for a
# camera that restarts its video or loses its network for a moment. A camera
# without a stream gets them once its device may be asked again after a failure.
_VIEW_PATIENCE: Final = 60

# Shortest time in seconds before a view asks for a still again after a missing
# one, whatever pace it was asked for: the error may come at once.
_VIEW_RETRY: Final = 1

# Seconds after which the MJPEG view of a camera that streams ends. Some
# browsers keep the views of closed pages open, each of which would have the
# device send its video for ever.
_VIEW_LIMIT: Final = 15 * 60

# Stills of the device a streaming camera asked for and did not get in time,
# in a row, after which its stills come from its stream for a while.
_STILL_FAILURES: Final = 3

# Time during which a streaming camera takes its stills from its stream once
# its device failed to deliver them, before the device is asked again.
_STREAM_STILLS: Final = timedelta(hours=1)


@dataclass(frozen=True, kw_only=True)
class TapoKasaCameraEntityDescription(
    TapoKasaEntityDescription, CameraEntityDescription
):
    """Describe a camera and the stream it plays.

    stream is the RTSP stream of the camera, None for a camera that only
    shows stills. device_still tells whether the stills the device takes
    with its main lens stand for the camera.
    """

    stream: TapoKasaStream | None = None
    device_still: bool = True


def _lensed(snapshot: TapoKasaSnapshot) -> bool:
    """Tell whether a device is a camera or a doorbell."""
    return snapshot.info.lensed


def _streams(snapshot: TapoKasaSnapshot) -> bool:
    """Tell whether a device serves RTSP streams, given a camera account.

    Only a mains powered camera or doorbell reached directly does: a battery
    powered device sleeps between events, and a camera paired with a hub is
    reached through the hub.
    """
    return snapshot.info.streams and is_root(snapshot)


def _streams_second_lens(snapshot: TapoKasaSnapshot) -> bool:
    """Tell whether a device serves the streams of a second lens."""
    return _streams(snapshot) and bool(secondary_lenses(snapshot))


def _shows_stills(snapshot: TapoKasaSnapshot) -> bool:
    """Tell whether a camera or doorbell serves no stream, given a camera account."""
    return _lensed(snapshot) and not _streams(snapshot)


# Camera of a device that serves no stream, the main entity of the device.
_STILL_CAMERA: Final = TapoKasaCameraEntityDescription(
    key="camera", name=None, query=catalog.DEVICE_INFO, exists_fn=_shows_stills
)

# Cameras of the devices of an entry that holds a camera account. The
# standard definition streams are disabled by default: each one repeats the
# view of a high definition stream, and every enabled camera is shown, and
# asked for stills, on the default dashboard. The second lens shows a view of
# its own, so its high definition stream is enabled. A device that serves no
# stream gets the same camera as without the account, under the same key.
_ACCOUNT_CAMERAS: Final = (
    TapoKasaCameraEntityDescription(
        key="camera",
        name=None,
        query=catalog.DEVICE_INFO,
        exists_fn=_streams,
        stream=TapoKasaStream.HD,
    ),
    TapoKasaCameraEntityDescription(
        key="sd_stream",
        translation_key="sd_stream",
        entity_registry_enabled_default=False,
        query=catalog.DEVICE_INFO,
        exists_fn=_streams,
        stream=TapoKasaStream.SD,
    ),
    TapoKasaCameraEntityDescription(
        key="second_lens",
        translation_key="second_lens",
        query=catalog.DEVICE_INFO,
        exists_fn=_streams_second_lens,
        stream=TapoKasaStream.SECOND_HD,
        device_still=False,
    ),
    TapoKasaCameraEntityDescription(
        key="second_lens_sd_stream",
        translation_key="second_lens_sd_stream",
        entity_registry_enabled_default=False,
        query=catalog.DEVICE_INFO,
        exists_fn=_streams_second_lens,
        stream=TapoKasaStream.SECOND_SD,
        device_still=False,
    ),
    _STILL_CAMERA,
)

# Camera of the devices of an entry without a camera account.
_CAMERAS: Final = (replace(_STILL_CAMERA, exists_fn=_lensed),)


def _setting(
    snapshot: TapoKasaSnapshot, key: str
) -> TapoKasaSwitchEntityDescription | None:
    """Return the switch description of a setting a device reports, if any."""
    return next(
        (
            description
            for description in SWITCHES
            if description.key == key
            and description.applies(snapshot)
            and description.reported(snapshot)
        ),
        None,
    )


@callback
def _async_applied_elsewhere() -> None:
    """Leave an update to the listener of the camera, which applies every update."""


async def _async_take_still(media: TapoKasaDeviceMedia) -> bytes:
    """Take a still with the media service of a device."""
    return await media.session.async_snapshot(
        user_id=await media.recordings.async_user_id()
    )


async def _async_taken(task: asyncio.Task[None]) -> None:
    """Wait for a still being taken, which goes on when its caller stops waiting.

    The removal of the camera and the stop of Home Assistant cancel it, which
    raises an error here: a cancellation would end the script that asked for
    the still without a word, and a camera without a still of the device would
    turn to its stream.
    """
    await asyncio.wait({task})
    if task.cancelled():
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="camera_removed"
        )
    task.result()


class TapoKasaCamera(TapoKasaEntity, Camera):
    """Camera showing the stream or the stills of a device."""

    entity_description: TapoKasaCameraEntityDescription

    _attr_brand = MANUFACTURER

    def __init__(
        self,
        coordinator: TapoKasaCoordinator,
        description: TapoKasaEntityDescription,
        member: str | None = None,
    ) -> None:
        """Initialize the camera and the options of its stream.

        The relay serves TCP alone. It dates the packets itself, so that they
        keep their times rather than get the irregular ones of their arrival.
        """
        super().__init__(coordinator, description, member)
        Camera.__init__(self)
        self.stream_options = {CONF_RTSP_TRANSPORT: "tcp"}
        # Relay of the streams of the device, None when the entry has none.
        self._relay = coordinator.config_entry.runtime_data.relay
        # Whether the camera left Home Assistant, after which it has no stream.
        self._left = False
        # Task that ends the stream, None before any.
        self._ending: asyncio.Task[None] | None = None
        # Latest still of the device, None before the first or after a failure.
        self._still: bytes | None = None
        # When the device may be asked for the next still, and the shortest
        # time between the end of a still and the next one.
        self._still_due = dt_util.utcnow()
        self._still_interval = (
            _BATTERY_STILL_INTERVAL
            if coordinator.device.info.battery_powered
            else _MAINS_STILL_INTERVAL
        )
        # Shortest time before a device that failed to take one is asked again.
        self._still_retry = max(self._still_interval, _STILL_RETRY)
        # Task of the config entry taking the latest still, None before any.
        self._still_task: asyncio.Task[None] | None = None
        # Stills asked for and not delivered in time, in a row, and until
        # when the stills come from the stream instead.
        self._still_failures = 0
        self._stream_stills_until = dt_util.utcnow()

    @property
    @override
    def available(self) -> bool:
        """Return False when the device or the stream of the camera is out of reach."""
        return super().available and (self.stream is None or self.stream.available)

    @override
    async def async_prepare_to_add_to_hass(self) -> None:
        """Let the camera play its stream, which Home Assistant asks for as it adds it.

        A camera that gets another entity ID leaves Home Assistant and is added
        again.
        """
        await super().async_prepare_to_add_to_hass()
        self._left = False

    @override
    async def async_added_to_hass(self) -> None:
        """Listen to the reads of the settings the camera shows as well.

        These listeners only tell the coordinator which reads the camera
        needs: every update reaches the camera through its own listener.
        """
        await super().async_added_to_hass()
        for query in _SETTING_READS:
            self.async_on_remove(
                self.coordinator.async_add_listener(_async_applied_elsewhere, query)
            )

    @override
    def _apply(self, snapshot: TapoKasaSnapshot) -> None:
        """Read privacy mode, motion detection and the model of the device.

        The camera can be switched on and off once the device reports its
        privacy mode, and streams while the device answers at its address.
        """
        motion = _setting(snapshot, _MOTION_DETECTION)
        self._attr_is_on = privacy_off(snapshot)
        self._attr_model = snapshot.info.model
        self._attr_motion_detection_enabled = (
            motion is not None and motion.value(snapshot) == motion.on_value
        )
        self._attr_supported_features = (
            CameraEntityFeature.STREAM
            if self.entity_description.stream is not None
            and not self.coordinator.displaced
            else CameraEntityFeature(0)
        ) | (
            CameraEntityFeature.ON_OFF
            if _setting(snapshot, _PRIVACY_MODE) is not None
            else CameraEntityFeature(0)
        )

    @override
    @callback
    def _handle_coordinator_update(self) -> None:
        """Stop what another device films once it answers in place of this one.

        The still kept may be one of that device, taken before a refresh met
        it, so another one is due once the device answers again.
        """
        if self.coordinator.displaced:
            self._still = None
            self._still_due = dt_util.utcnow()
            self._async_end_stream()
        super()._handle_coordinator_update()

    @callback
    def _async_end_stream(self) -> asyncio.Task[None]:
        """Have the stream end, and return the task that ends it.

        A single task ends it at a time, for whoever waits for the end.
        """
        if self._ending is None or self._ending.done():
            self._ending = self.hass.async_create_task(
                self._async_drop_stream(), f"{DOMAIN} end of {self.entity_id}"
            )
        return self._ending

    async def _async_drop_stream(self) -> None:
        """End the stream for good and forget it, the next request opening another.

        A stream Home Assistant preloads goes on once stopped, so the stream
        is given settings of its own first: the ones it holds are the
        preferences of the camera, which the next stream shares. It no longer
        tells the camera whether it plays either, since a camera being disabled
        has no state to write. The relay hangs up on the readers left, such as
        a WebRTC provider, once the stream has stopped: some versions of Home
        Assistant log an error for a stream cut before that. The stop goes on
        when it takes longer than the wait, and the relay then ends it: a stop
        given up would leave the stream playing for good if it had been asked
        to start meanwhile. A stop leaves the outputs of the stream as they are,
        with a recording waiting for the rest of the video for ever: they are
        ended as well, so that it writes what it has. They are ended last, since
        a part that reached one of them after its end would fail the player
        waiting for it.
        """
        outputs: Mapping[str, StreamOutput] = {}
        if (dropped := self.stream) is not None:
            self.stream = None
            dropped.dynamic_stream_settings = DynamicStreamSettings()
            dropped.set_update_callback(lambda: None)
            outputs = dropped.outputs()
            await asyncio.wait(
                {
                    self.hass.async_create_task(
                        dropped.stop(), f"{DOMAIN} stop of {self.entity_id}"
                    )
                },
                timeout=_STREAM_END_WAIT,
            )
        if self._relay is not None and (path := self.entity_description.stream):
            self._relay.hang_up(path)
        for output in outputs.values():
            output.cleanup()

    async def _async_stream_ended(self) -> None:
        """Wait for the end of the stream when it is under way.

        An address given before the end would be refused by the relay after it.
        """
        if self._ending is not None and not self._ending.done():
            await asyncio.wait({self._ending})

    @callback
    def _async_address(self, outlet: TapoKasaRelayOutlet) -> str | None:
        """Return the local address of the stream, None while it must not be played.

        There is none while another device answers at the address of the entry,
        nor once the camera has left Home Assistant, since nothing would end a
        stream opened by what still holds the camera.
        """
        if (
            self._left
            or self.coordinator.displaced
            or self._relay is None
            or (path := self.entity_description.stream) is None
        ):
            return None
        return self._relay.address(
            path,
            outlet,
            wait=self._async_first_segment
            if outlet is TapoKasaRelayOutlet.SEGMENTS
            else None,
        )

    @callback
    def _async_first_segment(self) -> float:
        """Return the seconds the first segment of the stream lasts at least.

        The relay asks as the stream integration begins to read, and completes
        that segment at once with copies of the latest key picture, for a
        player to begin without waiting. The result is 0, which asks for no
        copy, for a recording, which would begin with a still picture, and for
        a stream opened again whose player still has segments.
        """
        outputs = {} if self.stream is None else self.stream.outputs()
        if (
            RECORDER_PROVIDER in outputs
            or (output := outputs.get(HLS_PROVIDER)) is None
            or output.last_segment is not None
        ):
            return 0
        return output.stream_settings.min_segment_duration

    @override
    async def stream_source(self) -> str | None:
        """Return the address of the stream for what plays it, sound included."""
        await self._async_stream_ended()
        return self._async_address(TapoKasaRelayOutlet.LIVE)

    @override
    async def async_create_stream(self) -> Stream | None:
        """Return the stream of the stream integration, opened when there is none.

        It has an address of its own on the relay, apart from the one of
        stream_source. Nothing is waited for between the last look at the
        stream and the new one, so that two requests share one stream.
        """
        if self.stream is None:
            settings = await get_dynamic_camera_stream_settings(
                self.hass, self.entity_id
            )
            await self._async_stream_ended()
            if (
                self.stream is None
                and (source := self._async_address(TapoKasaRelayOutlet.SEGMENTS))
                is not None
            ):
                self.stream = create_stream(
                    self.hass,
                    source,
                    options=self.stream_options,
                    dynamic_stream_settings=settings,
                    stream_label=self.entity_id,
                )
                self.stream.set_update_callback(self.async_write_ha_state)
        return self.stream

    @callback
    def _async_check_still(self) -> None:
        """Raise an error when the camera must give no still.

        A camera that has left Home Assistant asks its device for nothing any
        more, whatever still holds it, such as a view of its stills. Another
        device that answers at the address would show what it films.
        """
        if self._left:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="camera_removed"
            )
        if self.coordinator.displaced:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="unexpected_device"
            )

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes:
        """Return a still of the camera, or raise an error that tells why it has none.

        The camera is checked again once the still is there: a refresh may
        have met another device while it was waited for, and the stream
        standing in for it would show what that device films. A stream that
        gives no picture fails with the trouble the relay has with it.
        """
        self._async_check_still()
        image: bytes | None = None
        with suppress(TimeoutError):
            async with asyncio.timeout(_PICTURE_WAIT):
                image = await self._async_still(width, height)
        self._async_check_still()
        if image:
            return image
        trouble = (
            None
            if self._relay is None or (path := self.entity_description.stream) is None
            else self._relay.trouble(path)
        )
        if trouble is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="camera_no_picture"
            )
        if isinstance(trouble, TapoKasaAuthError):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="camera_account_refused"
            ) from trouble
        raise HomeAssistantError(**error_translation(trouble)) from trouble

    async def _async_still(self, width: int | None, height: int | None) -> bytes | None:
        """Return a still from the device or from the stream, None without any.

        A streaming camera whose device failed to deliver its stills lately
        takes them from its stream without asking the device. The next key
        picture of the stream is waited for, since the latest one is missing
        before the stream plays, and as old as its last playback after that. A
        still keeps the stream going as a viewer does, for the ones asked for
        after it, since a stream that ends leaves the still being waited for
        without a picture.
        """
        description = self.entity_description
        image = (
            await self._async_device_still()
            if description.device_still
            and dt_util.utcnow() >= self._stream_stills_until
            else None
        )
        if (
            image is None
            and description.stream is not None
            and (played := await self.async_create_stream()) is not None
        ):
            played.add_provider(HLS_PROVIDER).idle_timer.awake()
            image = await played.async_get_image(
                width=width, height=height, wait_for_next_keyframe=True
            )
        return image

    @override
    async def handle_async_still_stream(
        self, request: web.Request, interval: float
    ) -> web.StreamResponse:
        """Show the stills one after the other, for as long as they come.

        A missing still is asked for again, and a view without any for a while
        ends, or at once when the camera left Home Assistant. A view that has
        begun has no way left to tell an error, which the web server would log
        as its own. The view of a camera that streams also ends after a while.
        """
        now = self.hass.loop.time
        latest = now()
        patience, limit = (
            (_VIEW_PATIENCE + self._still_retry.total_seconds(), inf)
            if self.entity_description.stream is None
            else (_VIEW_PATIENCE, latest + _VIEW_LIMIT)
        )

        async def _async_next_still() -> bytes | None:
            """Return the next still of the view, None to end it."""
            nonlocal latest
            while now() < limit:
                try:
                    image = await self.async_camera_image()
                except HomeAssistantError as err:
                    if self._left or now() - latest >= patience:
                        _LOGGER.debug("The view of %s ends: %s", self.entity_id, err)
                        return None
                else:
                    latest = now()
                    return image
                await asyncio.sleep(max(interval, _VIEW_RETRY))
            _LOGGER.debug("The view of %s ends after its longest time", self.entity_id)
            return None

        return await async_get_still_stream(
            request, _async_next_still, self.content_type, interval
        )

    async def _async_device_still(self) -> bytes | None:
        """Return the latest still of the device, taking a new one when due.

        A still being taken is waited for rather than asked for again, and a
        request that stops waiting leaves it to be taken for the next one. A
        streaming camera stops waiting after a few seconds and gives no still,
        so that its stream stands in, and so does a camera that has an older
        still, which it gives instead. The request that asked a streaming
        camera for a still counts whether it got it in time.
        """
        if asked := (task := self._still_task) is None or (
            task.done() and dt_util.utcnow() >= self._still_due
        ):
            task = self._still_task = (
                self.coordinator.config_entry.async_create_background_task(
                    self.hass,
                    self._async_refresh_still(),
                    f"{DOMAIN} still {self.entity_id}",
                )
            )
        if self.entity_description.stream is None:
            with suppress(TimeoutError):
                async with asyncio.timeout(
                    None if self._still is None else _STILL_WAIT
                ):
                    await _async_taken(task)
            return self._still
        image: bytes | None = None
        with suppress(TimeoutError):
            async with asyncio.timeout(_STILL_WAIT):
                await _async_taken(task)
                image = self._still
        if asked:
            self._count_still(image is not None)
        return image

    def _count_still(self, delivered: bool) -> None:
        """Count a still of the device a streaming camera asked for, got in time or not.

        A still delivered clears the count. The failures reaching the limit
        have the stills taken from the stream for a while, after which a
        single failure more starts that while again, until a still is
        delivered.
        """
        self._still_failures = 0 if delivered else self._still_failures + 1
        if self._still_failures >= _STILL_FAILURES:
            self._stream_stills_until = dt_util.utcnow() + _STREAM_STILLS
            _LOGGER.debug(
                "The device of %s did not deliver %s stills in a row in time, the"
                " stills of the camera come from its stream until %s",
                self.entity_id,
                self._still_failures,
                self._stream_stills_until,
            )

    async def _async_refresh_still(self) -> None:
        """Take a still with the media service of the device and keep it.

        A failure leaves no still, so that a streaming camera falls back on
        its stream rather than on an older still, and the device is not
        asked again before the retry delay. A refused password does not
        start the reauthentication of the entry: the media service answers
        apart from the connection the coordinator checks. A still that ends
        once a refresh met another device at the address is dropped, since
        that device may have taken it.
        """
        try:
            still = await _async_take_still(await self.coordinator.async_media())
        except (TapoKasaError, HomeAssistantError) as err:
            _LOGGER.debug(
                "No still from the media service of %s: %s", self.entity_id, err
            )
            self._still = None
            self._still_due = dt_util.utcnow() + self._still_retry
        else:
            if not self.coordinator.displaced:
                self._still = still
                self._still_due = dt_util.utcnow() + self._still_interval

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Stop taking a still and playing the stream once the camera is gone.

        The end of the stream is waited for, so that the device has a place
        for the entry set up again.
        """
        self._left = True
        if self._still_task is not None:
            self._still_task.cancel()
        await self._async_end_stream()
        await super().async_will_remove_from_hass()

    @override
    async def async_turn_on(self) -> None:
        """Switch privacy mode off, which unmasks the lens."""
        await self._async_switch(_PRIVACY_MODE, False)

    @override
    async def async_turn_off(self) -> None:
        """Switch privacy mode on, which masks the lens."""
        await self._async_switch(_PRIVACY_MODE, True)

    @override
    async def async_enable_motion_detection(self) -> None:
        """Switch motion detection on."""
        await self._async_switch(_MOTION_DETECTION, True)

    @override
    async def async_disable_motion_detection(self) -> None:
        """Switch motion detection off."""
        await self._async_switch(_MOTION_DETECTION, False)

    async def _async_switch(self, key: str, enabled: bool) -> None:
        """Write a setting the way its switch writes it, then read the device again."""
        if (setting := _setting(snapshot := self.coordinator.data, key)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="camera_setting_unsupported",
            )
        await self._async_write(
            setting,
            setting.switch_request(
                enabled, snapshot, None, main_lens(self.coordinator.device.lenses)
            ),
        )

    async def async_save_preset(self, name: str) -> None:
        """Save the current position of the motor as a preset."""
        await self._async_send(save_preset_request(self.coordinator.data, name))

    async def async_delete_preset(self, preset: str) -> None:
        """Delete a preset, given by identifier or by name."""
        await self._async_send(delete_preset_request(self.coordinator.data, preset))

    async def async_set_record_plan(
        self, enabled: bool, **days: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write the recording schedule, changing the days given."""
        await self._async_send(
            await async_record_plan_request(self.coordinator, enabled, days)
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the cameras of a device and of the cameras paired with it."""
    async_track_entities(
        entry,
        async_add_entities,
        TapoKasaCamera,
        _ACCOUNT_CAMERAS if CONF_STREAM_USERNAME in entry.data else _CAMERAS,
    )
