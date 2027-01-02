# Known limitations

This page lists what the integration cannot do, or does only in part, and
the device behaviours to plan around. The behaviours that no real device has
confirmed yet are listed in
[Test status](test-status.md#behaviours-not-confirmed-on-real-devices).

## Cameras and doorbells

- Battery cameras and doorbells, and the cameras shown through a hub, show
  still pictures at most: no video stream and no detection. The pictures are
  taken no more often than the camera is read, and the clock of these cameras
  cannot be synchronised. A camera on mains power added on its own has both
  the stream and the detections.
- The camera account must exist on the device for the streams, the
  detections and the clock; the integration does not create it. It is
  created in the Tapo app, under the settings of the device,
  **Advanced settings → Camera account**.
- Cameras accept only a few simultaneous video streams, the Tapo app and the
  recorders included. A C200, a C260 and a C310 serve two viewers of their high
  definition stream at once, whoever they are. TP-Link states that a camera
  gives up to two streams in high definition and two in standard definition,
  generally to three local viewers at most, and that a cloud subscription takes
  one of those in high definition.
- TP-Link also states that only two of these work together on a camera: the
  cloud storage, the recording on a memory card or a hub, and a program that
  reads its streams over the local network, such as Home Assistant. When the
  first two are on, the live video can stop or not open. Unconfirmed: whether
  the hub that records a camera takes the place of a viewer; a C260 paired with
  an H500 still serves two.
- Home Assistant takes one stream per camera entity while it plays, however
  many screens, recordings and other integrations read it. The *SD stream* and
  *Second lens* cameras each take one of their own. A *Second lens* camera also
  takes one while a dashboard shows its picture, and a camera set to preload
  its stream keeps one all the time. A stream is given back within a minute
  after the last page that shows it is closed.
- The live video has sound over WebRTC only. Over HLS, which Home Assistant
  uses when the browser does not play the format of the video or does not
  reach Home Assistant over WebRTC, it is silent and runs about two seconds
  behind what the camera films, or more on a page that shows more than two
  live videos without HTTP/2.
- The files of the `camera.record` action have no sound: the devices send
  G.711 audio, which the stream integration of Home Assistant leaves out. A
  recording started in the first seconds of a view begins with a still picture,
  the one that let the video open at once: for about three seconds, or about
  nine with a `lookback` of six seconds or more.
- The high definition stream of some cameras is H.265, which not every browser
  plays over WebRTC: Chrome plays it from version 136 and Safari from version
  18, Firefox does not. The *SD stream* camera is H.264, which every browser
  plays, on the models seen so far.
- The live video is served on the machine of Home Assistant alone. A WebRTC
  server that runs on another machine, or in a container with a network of its
  own, cannot read it: the live video is then played over HLS.
- The view that shows the stills of a streaming camera one after the other
  (MJPEG) ends after 15 minutes, since some browsers keep the views of closed
  pages open. Opening the page again starts another one.
- The stills and the recordings of a device share one media connection and
  take turns: a recording being downloaded can delay a still for a few
  seconds. The speaker has a connection of its own, which a device busy with
  other streams may refuse: the playback then fails with a message telling
  that the device is busy.
- The speaker plays one media at a time and cannot queue media. Two-way
  audio from the browser is not available.
- Recordings are converted on demand: the first playback of a recording
  waits for its download. The cache keeps the converted files for 3 days
  after their last use, within 1 GiB in total.
- Some cameras give each detection to a single receiver, as seen on a C260 with
  firmware 1.4.3: use their detection sensors in one place only. Beside another
  Home Assistant, another integration or a video recorder, some detections
  arrive late, are missed or end late, and a repair issue tells it (see
  [Detections](troubleshooting.md#detections)). After a power cut, Home
  Assistant itself can count as another receiver for up to 2 minutes.
- The firmware of some cameras keeps their detections from Home Assistant: a
  C230 (hardware 1) on 1.9.1 closes every request for them, and two C216 on
  1.3.1 and 1.3.2 refuse the right camera account for them. Their detection
  sensors stay unavailable, and a repair issue tells why.
- A camera that answered the requests for its detections, then closes all of
  them while it still accepts Home Assistant, is not told: its sensors stay
  available without detecting anything, even after a quick restart of the camera.
  Reload its entry (**⋮ → Reload**) when in doubt: the repair issue then shows
  after five minutes. A new firmware needs no such step, since Home Assistant
  then reloads the entry by itself.
- A detection sensor follows at most 16 lenses and rules of its device
  detecting at once, far more than a camera has: beyond that, the one that
  reported a detection the longest ago is forgotten, and the sensor can turn
  off while it still detects. One warning in the log tells it.
- The settings of a dual-lens camera are written for its main lens, which
  stands for the device. Its detection sensors follow both lenses, whatever
  the switches of the detections, and do not tell when a detection is turned
  off on both.
- The camera entities have no state attributes: presets are offered by the
  *Preset* select, the recording schedule and the device clock are only
  shown in the Tapo app, and the location of a device is not exposed, so it
  does not appear on the map.
- A preset name made of digits only is refused, since digits designate a
  preset by its identifier.
- A device whose firmware goes back to an older version, with a less safe
  login, is refused: the integration never sends the password in a form that
  can be replayed to a device that logged in more safely before. Update its
  firmware in the Tapo app, or delete its entry and add the device again;
  neither **Reauthenticate** nor **Reconfigure** is enough.

Details: [RTSP sessions and limits](../protocols/media.md#sessions-limits-and-transport),
[shared media service per device](../protocols/media.md#shared-media-service-per-device),
[recording view](../protocols/media.md#recording-view),
[detection events](../devices/cameras/detection.md#detection-events),
[another client of the detections](../protocols/events.md#another-client),
[detections never received](../protocols/events.md#behaviour-and-quirks),
[presets](../devices/cameras/ptz.md#presets),
[battery devices](../devices/cameras/power.md#integration-behaviour) and
[downgrade protection](../protocols/camera-channel.md#downgrade-protection).

## Doorbell rings

- A chime or a hub has to be paired with the doorbell in the Tapo app for its
  rings to be announced on the local network. A D205, a D235 and a D260
  announced nothing until one was. The chime can be unplugged afterwards.
  Unconfirmed: that a D130, a D210 and a D225 need one too.
- Without an announcement, expect the rings to be missed. They could only be
  learned from the last alarm of the doorbell, at its next read, and no
  doorbell was seen to report a press there (see
  [Test status](test-status.md#behaviours-not-confirmed-on-real-devices)). The
  doorbell keeps only its last alarm: a ring followed by another alarm, such as
  a motion, before that read would be missed in any case.
- A doorbell on your Wi-Fi announces its rings itself, even when a hub rings
  for it. An H200 announces those of a D230, which has no address on your
  network. Unconfirmed: that an H500 does as well.
- The announcement of a hub tells that one of its doorbells rang, not which
  one. With several doorbells on one hub, those added on their own included,
  the ring is given to the doorbell whose last alarm reports it. Since no
  doorbell was seen to report its rings there, expect the rings announced
  through a hub with several doorbells to be lost.
- When UDP port 20005 cannot be opened, for example because another program
  holds it without sharing it, a warning is logged and the rings are only
  looked for when the doorbells are read, up to 30 seconds later (10 minutes
  for a battery doorbell): expect most of them to be missed. The port is tried
  again every 30 seconds, and so is a socket lost while running, which is
  logged as a warning.
- While a doorbell, or its hub, does not answer, the ring still arrives when it
  is announced, and the *Doorbell* event stays available for it. That takes an
  open UDP port 20005, and a hub with a single doorbell. Otherwise the event is
  unavailable like the rest of the doorbell, and the rings made meanwhile are
  most likely missed.
- Nothing is announced while the doorbell is off or out of reach of the Wi-Fi,
  nor, for a D230, while its H200 is off or restarts, which takes about a
  minute.
- After a restart of Home Assistant or a reload of the entry, this only works
  once the doorbell, and its hub, have answered. The rings made before that
  are lost.
- The *Doorbell* event of a doorbell that lost its power therefore stays
  available. To tell whether the doorbell answers, look at another of its
  entities.
- A ring announced while the hub lists its doorbell out of reach starts no
  automation: the event is unavailable then.
- A ring announcement can be sent by any device of the local network: treat
  it as a hint for automations, never as a proof that someone is at the
  door.

Details: [ring announcement](../devices/doorbells.md#ring-announcement-on-udp-port-20005),
[last alarm](../devices/doorbells.md#last-alarm-read) and
[how the integration receives rings](../protocols/events.md#how-the-integration-receives-rings).

## Hubs and paired devices

What a hub relays:

- The cameras and doorbells on your Wi-Fi that a camera hub lists, which are
  all those of an H500 and those that keep their recordings on an H200 from
  firmware 1.6, get no stream, no still, no settings and no ring through the
  hub, since the hub relays no request to them: they only get the three
  diagnostic sensors *Recording to hub storage*, *Continuous recording* and
  *Backup Wi-Fi*, disabled by default. Add such a camera on its own for
  everything it offers directly, from its offer under *Discovered* or by its
  address: it stays the same device, and keeps these three sensors (see
  [Cameras a hub lists](configuration.md#cameras-a-hub-lists)). Unconfirmed:
  which firmware of the H500 lists these cameras (one H500 on firmware 1.3.18
  answered that the read is not supported), and what the three diagnostic
  sensors mean.
- The recordings an H500 keeps for its cameras, and an H200 for the Wi-Fi
  cameras that record on it, are not shown in Home Assistant, even once the
  camera is added on its own: watch them in the Tapo app. Such a camera only
  shows the recordings of its own memory card.
- A camera that goes from one kind to the other, as when a battery camera an
  H200 relayed by radio joins your Wi-Fi and keeps its recordings on the hub,
  is set up again on the same device: its entities go once the hub lists it
  the other way, after a minute or two at most, and the others come at the
  next read of the hub.
- The firmware of a battery device paired with a hub is passed on by the
  hub when the device wakes up, which can take long: the installation
  started from Home Assistant may end before the device runs the new
  version.
- The restart of a paired device and the minimum and maximum temperatures of a
  valve are disabled by default, and so are the comfort sensors of a
  temperature and humidity sensor. Unconfirmed: that a paired device restarts
  on request, and that a valve set to another range takes back the ends of its
  own, 5 and 30 °C (see
  [Test status](test-status.md#behaviours-not-confirmed-on-real-devices)).
- A hub can keep listing a device as within reach for hours after it stopped
  answering, for example once its battery is flat, with its last readings: a
  T100 without its battery stayed so for at least 13 hours. The *Battery low*
  sensor gives the earlier warning.

One device per product:

- A sensor, button, switch or valve paired with another hub becomes a new
  device in Home Assistant, with new entity IDs, and leaves the entry of its
  earlier hub once that hub no longer lists it. Only cameras and doorbells
  keep their device from one hub to another.
- A camera with an entry of its own shows its own recordings only: any its
  hub keeps for it are shown when the hub shows the camera, that is while its
  own entry is disabled, deleted or unable to reach it, and only for a battery
  camera an H200 relays by radio.
- A camera whose own entry cannot reach it is shown in full through its hub
  only when the hub relays it. A camera on your Wi-Fi, as those of an H500,
  has nothing but the three diagnostic sensors of the hub until its own entry
  reaches it again.
- A camera that two hubs list is linked to one of them. The other one takes it
  over once the first stops listing it, or once the entry of the first is
  disabled, deleted or fails to be set up, not when the first hub merely stops
  answering. When the entry of the first is deleted while the other hub is not
  connected, the camera only comes back once that hub answers, and the helpers
  that followed its entities are lost.
- Unconfirmed: whether a hub lists a camera paired again under a new
  identifier. If it does, the camera waits until the hub drops the earlier
  one, a minute or two later. Unconfirmed: whether a hub can refuse one of its
  two lists alone and for good; the camera would then only come back once the
  entry of the hub is reloaded.
- A hub that lists a camera under another MAC address than the one the camera
  gives itself, which no hub is known to do, is recognised as long as the
  device or its own entry exists. When both are deleted, nothing joins the
  two any more, and the camera starts afresh.
- The link to a recording saved in a dashboard or an automation before the
  camera changed entries no longer opens: pick the recording again in the
  media browser.
- When the power is cut within seconds of the deletion of an entry while every
  entry left is disabled, Home Assistant starts without running the
  integration, and the devices of the deleted entry leave for good: a camera
  added again then gets a new device, without its area, name and labels.

Search of the cameras a hub lists:

- It finds the cameras on the networks Home Assistant is on, or next to the
  hub when the hub is on another network; any other is added by its address.
- A battery camera that sleeps is found later than the others: about a quarter
  of an hour later at the soonest, or 6 hours later when the hub is on another
  network. It answers the search without waking, as seen on a C425, a C460 and
  a TD21 attached to no hub. Unconfirmed: that it does while it is attached to
  a hub; one that is not offered is added by its address.
- Two devices that answer with the same MAC address are both ignored: give
  the camera a fixed address in your router and add it by that address.
- An offer keeps the address its device was found at, even when the device
  takes another one while the offer waits: add the device by its current
  address then, which closes the offer.
- An offer that ended without an entry comes back only once the entry of the
  hub is reloaded, Home Assistant is restarted, or the hub lists the camera
  again.

Details: [cameras listed apart](../devices/camera-hubs.md#cameras-listed-apart-getgeneraldevicelist),
[one device per product](../devices/camera-hubs.md#one-device-per-product),
[device registry of a hub entry](../devices/camera-hubs.md#device-registry),
[firmware of a paired device](../devices/hub-children.md#firmware),
[writes of a valve](../devices/hub-children.md#writes) and
[availability of a paired device](../devices/hub-children.md#availability).

## Events of paired devices

The events of the devices paired with a hub are read from the logs the hub
keeps, a few seconds after they happen:

- What a log held before its event entity was enabled, before Home
  Assistant started, before the entry was reloaded, or before the hub
  listed again a device it had left out of its child list, is never fired:
  presses made while Home Assistant was stopped are lost, not replayed, and
  so are those made while the hub did not list the device, which may have
  been paired anew meanwhile. A device the hub lists as out of reach keeps
  its log: what the log gets meanwhile is fired once the device is back
  within reach.
- An entry older than 2 minutes by the clock of the hub when it would be
  fired is dropped, so that a press read late, after an outage, does not
  start an automation. The hub stamps its entries by its own clock, so a
  clock that is merely wrong does not drop presses; when an entry looks
  that old, the time of the hub is read again first if the integration last
  noted it over a minute ago, so that a hub that restarted or had its clock
  set keeps its presses. A press is dropped by mistake only when that read
  of the time fails, which is logged. The *Clock offset* sensor of the hub
  shows how far its clock is from Home Assistant, and its *Synchronize
  clock* button or the *Synchronize the clock* option sets it.
- At most 50 new entries of one device are fired in one cycle: older ones
  are dropped, with a warning in the log.
- The low battery entries of the logs fire no event: the *Battery low*
  sensor shows the battery state.
- A button paired with a camera hub can keep its log empty whatever the
  presses, as an S200B on firmware 1.13.0 paired with an H200 on firmware
  1.6.1 does: such a button then fires no event.

Details: [reading the log without losing or repeating events](../devices/hubs.md#reading-the-log-without-losing-or-repeating-events),
[how the integration reads the trigger logs](../protocols/events.md#how-the-integration-reads-them)
and [hubs of the camera dialect with smart children](../devices/hubs.md#hubs-of-the-camera-dialect-with-smart-children).

## Radiator valves

- Summer mode, the schedules, the window and early start settings, the
  boost and the hold of the radiator valves are only set in the Tapo app:
  the integration shows summer mode, boost and hold, and does not expose the
  schedules.
- A schedule of the valve keeps changing its target besides the automations
  of Home Assistant.

Details: [summer mode](../devices/hub-children.md#summer-mode),
[schedules](../devices/hub-children.md#schedules) and
[KE110 radiator valve](../devices/hub-children.md#ke110-thermostatic-radiator-valve).

## Other devices and features

- Device triggers are not offered: the event entities give every press and
  alert as an event type, which automations trigger on (see
  [Examples](examples.md)).
- The infrared remotes of an H110 hub get no entity. A device paired with a
  hub whose family the integration does not know yet only gets the entities
  every paired device has.
- The ringtone settings of a chime are offered for at most 32 of the
  doorbells it lists as paired, each once: an entry that is not a MAC
  address is ignored, and a longer list is noted once in the debug log.
- The firmware of a chime cannot be installed from Home Assistant: its
  entity only shows the versions and the download progress.

Details: [infrared functions of the H110](../devices/ir-hubs.md),
[other categories of paired devices](../devices/hub-children.md#other-categories),
[paired doorbells of a chime](../devices/chimes.md#paired-doorbells) and
[firmware of a chime](../devices/chimes.md#firmware-1).

## Sharing a device with another integration

- Another integration of Home Assistant also discovers and controls Tapo
  cameras, hubs and doorbells: set each device up in only one integration,
  or ignore its discovery in the other. A device set up in both is reported
  by a warning in the log.
- An H200 keeps one session per account, as seen on firmware 1.7.7: another
  program that logs in to it locally with the same account, the Tapo app
  included, ends the session of this integration, and the other way round.
  Unconfirmed: that the other hubs do the same. The integration then logs in
  again, sends once more a request the hub turned down without carrying it out,
  never sends twice a change the hub may already have made and never fires an
  event twice, but its entities can become unavailable meanwhile. Set each hub
  up in one integration only.

Details: [quirks and failure modes of a hub](../devices/hubs.md#quirks-and-failure-modes) and
[sessions of a camera hub](../devices/camera-hubs.md#refresh-constraints-of-children).

## Features not offered

The integration does not offer the following features and options:

- A sound detection sensor: use the noise detection of Home Assistant based
  on FFmpeg, set up in YAML only, with the input
  `rtsp://<camera user>:<camera password>@<host>:554/stream1` (`stream2`
  for the standard definition). Percent-encode the user name and password,
  and keep the whole address in `secrets.yaml`, since it holds the camera
  account. It reads the camera on its own, and so takes one of its video
  streams.
- A background synchronisation of the recordings to disk, and a media
  download event.
- Live view over the proprietary media service of the device: live view
  needs the camera account (**Advanced settings → Camera account** in the
  Tapo app), on cameras on mains power too. Without it, the camera shows
  stills.
- Two-way audio: the *Speaker* plays media, not the microphone of the browser.
- An MJPEG live view mode and extra FFmpeg arguments: the live video is
  played over WebRTC or HLS, without being encoded again.
- Options for custom stream addresses or for another transport of the streams
  (UDP, multicast or HTTP): the integration reads them over TCP, which every
  network carries without a loss.
- A *Show on map* option: the location of a device is not exposed.
- ONVIF webhooks: Home Assistant asks the device for its detections over
  ONVIF, which works whatever the address of Home Assistant.
- An option to turn the motion sensors off: disable the detection entities
  that are not wanted; with all of them disabled, the ONVIF subscription
  stops.
- Order and thumbnail options of the media browser: days and recordings
  are listed newest first.
- An option choosing the transport or the login method: the login scheme is
  learned when the device is identified, and learned again after a firmware
  update changes it.
- Hour offsets for the clock synchronisation: the clock is set in UTC and
  the device applies its own time zone, which the *Time zone* entity sets,
  and its own daylight saving rule. A C200 was seen to stop applying that
  rule once its clock is set, until it restarts: the time it shows is then
  one hour late in summer, while its events and recordings stay right. A
  camera kept off the internet that loses its clock when it restarts is set
  again at once, and stays one hour late. An offset would show the right time
  but date the events and recordings wrongly.
- A polling interval option (see
  [Refresh on your own schedule](data-updates.md#refresh-on-your-own-schedule)).

Details: [how the integration uses RTSP](../protocols/media.md#how-the-integration-uses-rtsp),
[media source](../protocols/media.md#media-source),
[setting the clock](../devices/cameras/system.md#setting-the-clock) and
[identification again after a firmware update](../protocols/discovery.md#identification-again-after-a-firmware-update).
