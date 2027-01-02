# Test status

This page describes how the integration is tested, lists the device
behaviours that no real device has confirmed yet, and tells how owners of
the devices can help confirm them.

## How the integration is tested

The test suite runs against synthetic answers shaped on a C100, a C225, a
C246D, a D225, an H200 and an H500 with cameras, a doorbell or sensors
paired, an H100 and a KH100 on each of their login schemes, an H110, a
D100C, and every device listed under
[Devices paired with a hub](devices.md#devices-paired-with-a-hub). The
devices are simulated at the network level: the code of the integration
runs unchanged, logins and ciphers included, against fake devices that
answer as the real ones do.

- Every module of the integration is covered by the tests line by line and
  branch by branch: the validation, run at every change and every night,
  fails as soon as one module has a line or a branch that no test runs.
- The code is checked with the strict typing options that Home Assistant
  applies to its strictest integrations.
- The entities and the diagnostics of every simulated device are compared
  with reference snapshots.
- Fault tests replay the setup, a refresh, writes and a cycle of trigger
  logs with one fault at one step: one fault of each kind per class of step
  at every run, and every fault at every step every night.
- Random histories are played through Home Assistant: a hub that lists
  devices out of reach and back, pairs new ones, cuts its lists short, loses
  sessions and connections, starts its log identifiers over and has its
  devices pressed, while a second hub lists the same cameras and the user
  unpairs and deletes devices, enables and disables event entities, reloads,
  disables, deletes and adds again the entry of the hub or of one of its
  cameras, restarts Home Assistant and installs firmware: each device must
  keep its ID, its name and its area throughout; and, for each
  login scheme, a device that forgets its sessions, garbles answers,
  restarts or is bound to another account.
- A power cut right after the deletion of an entry is played at the next
  start, before what Home Assistant had left to store reached its files: each
  camera goes to the entry or the hub that stands for it, with its entities.
- Every night, and before each release, answers captured from real devices
  of the supported families are replayed through the integration: each
  device is identified from its discovery answer, set up with every
  platform, refreshed, asked for its diagnostics and unloaded, and each step
  is checked. A version that fails the replay is not released.
- Every week, mutation testing changes the code of the client one detail at
  a time and checks that the tests notice each change.
- Every night, the whole suite runs in random orders, and the tests of the
  events, the coordinators, the protocols, concurrency, discovery and the
  owner of each device run fifty times each, to find tests that depend on
  their order or fail at times.
- Every rule of the Home Assistant quality scale up to Platinum is met: 52
  rules are done and 2 are exempt with their reason, since the integration
  offers no automation conditions and no automation triggers of its own
  (its presses, turns and alerts are event entities).

These tests stand in for real devices, but they cannot tell how a firmware
behaves where nothing shows it. A model whose dialogue with the integration
no capture of a real device and no released implementation in use for that
model proves, and that was not tried on a real device, is shown as
*Untested* in [Supported devices](devices.md#statuses).

## Live video on real cameras

The way the live video is read, dated and served again was tried on two C260,
whose high definition stream is H.265 in 4K and whose *SD stream* is H.264,
with a trial version of the relay:

| What | Result |
|---|---|
| High definition over HLS, in the page of Home Assistant in WebKit, the engine of Safari | Five openings out of five, the two cameras in turn: a picture 0.3 to 0.9 seconds after the click, about two seconds behind the camera, with one session per camera |
| *SD stream* over HLS, in the same page | A picture after 0.8 to 1.6 seconds |
| *SD stream* over WebRTC, with a test client | First picture after 0.3 to 0.4 seconds, or 0.04 seconds while the stream already plays, with the sound |
| High definition over WebRTC, with a test client that does not play H.265 | The sound comes; the pictures were not looked at |
| Times of the pictures, both cameras and both streams | Regular, none repeated nor going back |

With the relay the integration contains, a C260 was then watched in Safari, in
the page of Home Assistant: the video starts within three seconds and stays
less than three seconds behind the camera. *Privacy mode* switched on during
the live video turns the picture black without stopping it, and the view comes
back once it is off: both streams of the camera do so.

What was not tried is among the items below.

## Firmware installation on a real camera

A C260 was updated from 1.3.2 to 1.4.3 with the *Install* button of Home
Assistant. The camera took the request at once, went away for a little more than
a minute, and came back on the new firmware 1 minute 47 seconds after the
request. Its entry was then reloaded by itself, without asking for the password
again.

## Detections of a camera with two receivers

What a camera does when two programs receive its detections was measured on a
C260 with firmware 1.4.3, with test programs and somebody walking by:

| What | Result |
|---|---|
| One receiver | No request turned away. For some minutes, a part of them ended early, without any effect |
| Two receivers, two passes | Each message went to one of them only. One learned of the first pass about 10 seconds late and missed the start of the second one. Each missed the end of a detection, which stayed on for it |
| A second receiver that registers and asks for nothing | Requests of the first one turned away, until the registration of the second one ran out |
| A second receiver that asks as well | Some requests of each turned away, and some never answered |
| A receiver that leaves | The next request of the other one refused. Its requests are then served again, or it has to register again |
| A detection that lasts | Told again at every request, then its end once |

The sensors of Home Assistant were then followed on the same camera, beside a
second receiver that waits for a minute at each request, with nobody walking
by:

| What | Result |
|---|---|
| The second receiver comes | Warning and repair after 13 minutes. The sensors stay available |
| It leaves, after 20 minutes | Home Assistant registers again at once. The sensors stay available |
| Home Assistant is alone again | The repair goes 17 minutes after the departure |

How a detection ends beside another receiver was only checked against a
simulated camera.

## Behaviours not confirmed on real devices

The following behaviours have not been confirmed on real hardware yet. Each
item tells what would confirm it and links to the section that holds its
details.

- Unconfirmed: how many video streams a camera of another model than the C200,
  C260 and C310 serves at once, these three serving two viewers of their high
  definition stream, and whether a camera hub that records a camera takes one
  of its places. TP-Link counts the recording on a hub like the one on a memory
  card, yet a C260 paired with an H500 still serves two viewers. Opening
  streams one by one until the refusal, with and without the hub, would confirm
  it.
  Details: [sessions, limits and transport](../protocols/media.md#sessions-limits-and-transport).
- Unconfirmed: how the live video behaves in Chrome and Firefox, over WebRTC in
  the page of Home Assistant, in a session of several hours, and with a camera
  of another model than the C260: a high definition stream in H.264, a second
  lens, a doorbell. Over WebRTC, H.265 takes Chrome 136 or Safari 18 at least,
  and Firefox does not play it. The sound, the delay and the log of such a
  session would tell.
  Details: [how the integration uses RTSP](../protocols/media.md#how-the-integration-uses-rtsp).
- Unconfirmed: what the live video becomes while privacy mode masks the lens,
  on a camera of another model than the C110, C200, C216, C225 and C260. These
  five go on sending pictures, such as black ones on a C260 or a still one on a
  C200, except a C225 (hardware 2.0) on firmware 1.0.7, which stops. The live
  video shown while *Privacy mode* is switched on and off, with debug logging
  on, would tell.
  Details: [errors of the live video](../protocols/media.md#errors-of-the-live-video)
  and [privacy mode](../devices/cameras/image-and-light.md#privacy-mode).
- Unconfirmed: that a camera of another model than the C260 installs the
  firmware Home Assistant asks it to with the request the integration sends
  first, how long it takes, on a battery camera above all, and the states it
  reports meanwhile. A C210 on a firmware of 2022 installed one asked from Home
  Assistant in the older form of that request, which the integration only sends
  when the camera refuses the first one. The log of an installation, with debug
  logging on, would tell.
  Details: [installing a firmware](../devices/cameras/system.md#installing).
- Unconfirmed: what a camera answers to one viewer too many, on another model
  than the C200, C260 and C310: the message shown could name the wrong reason.
  The log of a camera watched by several players at once would tell.
  Details: [sessions, limits and transport](../protocols/media.md#sessions-limits-and-transport).
- Unconfirmed: what a camera answers to a wrong camera account, on another model
  than the C310 and C500: the message shown could name the wrong reason. The log
  of an entry whose camera account was changed in the Tapo app, while its live
  video is shown, would tell.
  Details: [errors of the live video](../protocols/media.md#errors-of-the-live-video).
- Unconfirmed: how many wrong logins make a camera lock its video, how long the
  lock lasts, and which models other than the C100 and C200 have it. The log of
  a camera in that state, with debug logging on, from the first refusal to the
  return of the video, would tell.
  Details: [sessions, limits and transport](../protocols/media.md#sessions-limits-and-transport).
- Unconfirmed: whether a camera of another model than the C260 gives each
  detection to a single receiver. A C120 and a C125 on firmware 1.1.12 left a
  detection on, or never told one, until the second receiver was removed, and a
  TC55 on 1.2.3 stopped answering beside one, while two C110 served two
  receivers, and a C575D on 1.0.5 told its detections to one while another was
  connected. The `events` block of the diagnostics of the camera would tell:
  `signs` grows to 10 within 10 to 20 minutes while something else receives its
  detections.
  Details: [behaviour and quirks](../protocols/events.md#behaviour-and-quirks).
- Unconfirmed: which further models repeat a detection while it lasts, as a
  C260, a C210 on firmware 1.2.5, a C320WS (hardware 2.0) on 1.3.5 and a D130,
  for its packages, do. The `events` block of the diagnostics of the camera,
  downloaded after somebody walked by, would tell: `repeated` names the
  detections it repeats.
  Details: [behaviour and quirks](../protocols/events.md#behaviour-and-quirks).
- Unconfirmed: how the repair of a camera that closes every request for its
  detections behaves on a real one. It was only checked against a simulated
  camera, from what owners saw of a C230 (hardware 1, firmware 1.9.1) and of a
  C220 (hardware 1, firmware 1.4.4), which closes the requests while nothing
  moves, as the C230 may do too. The `events` block of the diagnostics of such a
  camera, ten minutes after a restart of Home Assistant then after somebody
  walked by, would tell: `answered` counts the requests it answered.
  Details: [behaviour and quirks](../protocols/events.md#behaviour-and-quirks).
- Unconfirmed: which firmware lets a C216 accept the right camera account for
  its detections. Two of them, on 1.3.1 and 1.3.2, refuse it. Detection sensors
  that become available after a firmware update, and its version, would tell.
  Details: [faults and errors](../protocols/events.md#faults-and-errors).
- Unconfirmed: how the detection sensors behave on a real camera while another
  Home Assistant or a video recorder receives its detections: how late the end
  of a detection shows, and whether one ends while somebody is still there. The
  log of such a camera, with debug logging on, would tell.
  Details: [end by silence](../protocols/events.md#end-by-silence).
- Unconfirmed: the load of the live video on a small machine, such as a
  Raspberry Pi, with a 4K stream on two screens. The processor and memory use
  shown by Home Assistant meanwhile would tell.
  Details: [limits of the relay](../protocols/media.md#limits-of-the-relay).
- Unconfirmed: whether the C246D accepts its clock being set over ONVIF with
  the camera account, as the C100, C101, C120, C200, C210, C211, C220, C225,
  C320WS, C500 and D225 do, and so for the models not named here. A press of
  *Synchronize clock* on such a camera, with debug logging on, would confirm
  it.
  Details: [setting the clock](../devices/cameras/system.md#setting-the-clock).
- Unconfirmed: at which request of its login a camera or a camera hub stops
  when another client logs in at the same moment. With debug logging on, the
  line *Login crossed by another one on the device, at its …* would tell: it
  ends with *first request* or *digest*.
  Details: [crossed logins](../protocols/camera-channel.md#crossed-logins).
- Unconfirmed: whether a camera hub serves the media of two of its cameras
  (stills, speaker, recordings) at the same time; the integration opens one
  media connection per camera for its stills and recordings, and another while
  its speaker plays. One H500 on firmware 1.3.24 refused a second connection
  for the same camera while it sent one of its recordings, which does not tell
  whether the limit holds per camera or for the hub. Stills of two cameras of
  one hub asked for at once, with debug logging on, would tell.
  Details: [limits of a camera hub](../devices/camera-hubs.md#limits) and
  [media of a child](../devices/camera-hubs.md#media-of-a-child).
- Unconfirmed: whether every camera hub sends the recordings of its paired
  cameras in the way known from an H200 on firmware 1.6.1 and 1.7.7, and lists
  a month of their days within its time limit. A recording of a paired
  camera played through an H200 on other firmware, with debug logging on, would
  tell.
  Details: [hub children](../protocols/media.md#hub-children) and
  [days with recordings](../protocols/media.md#days-with-recordings).
- Unconfirmed: whether an H500 offers the detections of its cameras over ONVIF
  at its own address. An H200 does not: it has no ONVIF service, and a battery
  camera it relays, in its child list, has no address of its own on the local
  network. A camera on your Wi-Fi, which a hub lists apart, gives its
  detections at its own address, once added on its own (see
  [Cameras a hub lists](configuration.md#cameras-a-hub-lists)). Through the
  hub, cameras are given no detection sensor: their detections are only known
  from their last alarm and the detection list of their recordings. An ONVIF
  client pointed at port 2020 of an H500 with cameras attached to it, asked for
  the event service, would tell.
  Details: [events of a camera hub](../devices/camera-hubs.md#events).
- Unconfirmed: why one C410 on firmware 1.2.1, attached to an H200 on 1.7.7,
  refuses the password of the TP-Link account when it is reached directly, and
  whether other cameras attached to a hub do. Two C260 and a C530WS attached to
  an H500, and three C425, a C410 and a C460 attached to an H200, accept it.
  The message shown when such a camera is added by its address, with debug
  logging on, would tell.
  Details: [cameras listed apart](../devices/camera-hubs.md#cameras-listed-apart-getgeneraldevicelist)
  and [H500](../devices/camera-hubs.md#h500).
- Unconfirmed: where a battery camera an H200 relays records when it has a card
  slot of its own, those without one (C400, C420, D230) recording on the card
  of the hub, and whether a relayed camera accepts a firmware installation
  asked from Home Assistant, as it accepts one from the Tapo app. The
  recordings Home Assistant still shows of the camera once the card is taken
  out of the hub, and an update of the camera installed from Home Assistant,
  would tell.
  Details: [unconfirmed points of the camera hubs](../devices/camera-hubs.md#unconfirmed-points).
- Unconfirmed: that a D130, a D210 and a D225 announce their rings only while a
  chime or a hub is paired with them, as a D205, a D235 and a D260 do, and that
  an H500 announces the rings of a D230 paired with it from its own address, as
  an H200 does. A packet capture of a few presses on UDP port 20005, with and
  without a chime or a hub paired, would confirm them.
  Details: [ring announcement](../devices/doorbells.md#ring-announcement-on-udp-port-20005).
- Unconfirmed: that only a press sends an announcement, not an answer to the
  visitor for example, and that a press is announced during the silent hours of
  a chime. A press makes one announcement on a D235 and three on a D130, which
  the integration merges when they are less than 2 seconds apart. A packet
  capture of a whole visit on UDP port 20005, the answer included, and of a
  press during the silent hours, would tell.
  Details: [ring announcement](../devices/doorbells.md#ring-announcement-on-udp-port-20005).
- Unconfirmed: whether any doorbell reports its rings in its last alarm, under
  the type `ring` or `doorbell`, which the integration takes as a press. None
  was seen to: a D130 read within seconds of three presses still gave `motion`,
  at the time of an earlier alarm, and a D210 on its battery does not update
  this read. The diagnostics of a doorbell downloaded right after a press, then
  again a minute later, would tell.
  Details: [last alarm read](../devices/doorbells.md#last-alarm-read).
- Unconfirmed: whether the sensitivity of the package detection travels as a
  number or a text, and whether 0 is accepted; and what a camera answers to the
  read of the settings of the area intrusion detection, and the requests that
  change them and its areas. A read and a write of the package detection on a
  D130, and a capture of the settings of a TC65 or a C320WS (hardware 2.0),
  would confirm them.
  Details: [package detection](../devices/cameras/detection.md#package-detection)
  and
  [area intrusion detection](../devices/cameras/detection.md#area-intrusion-detection).
- Unconfirmed: how often the socket that receives the rings is lost in
  practice; it is opened again 30 seconds later. A warning *Doorbell ring
  listener lost its socket* in the log of a running installation would show
  it.
  Details: [how the integration receives rings](../protocols/events.md#how-the-integration-receives-rings).
- Unconfirmed: that a doorbell still announces a ring while it is asleep, cut
  off from the internet or refuses the login of Home Assistant, and that the
  hub of a D230 does while it does not answer. The simulated devices do. A
  doorbell that is off or out of reach of its Wi-Fi announces nothing, and
  neither does a D230 while its H200 is off or restarts. A press while the
  other entities of the doorbell are unavailable would confirm it.
  Details: [announcements while the doorbell or its hub does not answer](../devices/doorbells.md#announcements-while-the-doorbell-or-its-hub-does-not-answer).
- Unconfirmed: which cameras stop applying daylight saving time once their
  clock is set, until they restart. A C200 (hardware 3.0) does on firmware
  1.3.15 and 1.4.2, and a C200 (hardware 5.0) on 1.2.3 probably does; a C225 on
  1.0.17, a C220 (hardware 1.0) on 1.1.9 and a C320WS show the right time, but
  another C320WS may not. The time written on the picture before and after a
  press of *Synchronize clock* in summer, and the diagnostics downloaded after
  it, would tell.
  Details: [setting the clock](../devices/cameras/system.md#setting-the-clock).
- Unconfirmed: whether a smart hub answers the reads of several paired
  devices in one request: the integration tries, and asks for each device
  on its own from the first refusal. The diagnostics of a smart hub with
  several devices paired and their event entities enabled, which tell
  whether the reads travel together, would confirm it.
  Details: [several devices in one query](../protocols/requests.md#several-children-in-one-query).
- Unconfirmed: the names under which a temperature and humidity sensor logs
  its comfort alerts other than *too dry*: an entry of an unknown name fires
  nothing. The log of a T310 or T315 after each alert would confirm them.
  Details: [event entities](../protocols/events.md#event-entities).
- Unconfirmed: whether a camera hub lists a camera on your Wi-Fi, apart from
  its child list, under the identifier the camera reports in its own identity,
  as an H200 does for a C420 of its child list. A camera listed under another
  identifier is recognised as the product of its own entry by its MAC address
  alone; no hub is known to list a camera with the MAC address of the hub. The
  diagnostics of the hub and of the camera added on its own, side by side,
  would confirm it.
  Details: [one device per product](../devices/camera-hubs.md#one-device-per-product).
- Unconfirmed: that the cameras and doorbells on your Wi-Fi that a hub lists
  (apart from its child list) answer the search its hub entry makes on the
  network while they are attached to the hub. Battery devices attached to no
  hub answer it even asleep, as seen on a C425, a C460 and a TD21. The
  diagnostics of the hub, whose `camera_search` counts the cameras found and
  those still searched for, would confirm it.
  Details: [battery devices asleep](../protocols/discovery.md#battery-devices-asleep).
- Unconfirmed: whether a camera or a doorbell that joined the Wi-Fi of its hub
  rather than yours (*Wi-Fi Backup*) keeps its address on your network. If it
  does not, its own entry is unavailable, and its detections and rings are lost
  meanwhile. The address of such a camera in the router would tell.
  Details: [Wi-Fi Backup](../devices/camera-hubs.md#wi-fi-backup-and-storage-of-a-camera-listed-apart).
- Unconfirmed: whether a camera hub can refuse one of its two lists alone and
  for good, and whether it gives a camera paired again, after a reset above
  all, another identifier. One H500 on firmware 1.3.18 refused the list of the
  cameras on your Wi-Fi while it answered its child list; whether it always
  does is not known. The diagnostics of the hub before and after a camera is
  paired again would tell.
  Details: [device registry of a camera hub](../devices/camera-hubs.md#device-registry).
- Unconfirmed: that an S210 or S220 accepts the change of its status LED, a
  sensor paired with a camera hub the change of its temperature unit, as a T315
  paired with a smart hub does, a smart hub the setting of its clock and a
  radiator valve the change of its minimum and maximum temperatures back to the
  ends of their range (5 and 30 °C, the values every valve seen holds, or 41
  and 86 °F), and that a paired device restarts on request. The LED of a
  switch, the minimum and maximum temperatures of a valve and the restart are
  disabled by default. Each change made once on a real device, with the
  diagnostics before and after, would confirm it.
  Details: [battery light switches](../devices/hub-children.md#s210-and-s220-battery-light-switches),
  [writes of a valve](../devices/hub-children.md#writes) and
  [unconfirmed points of the smart hubs](../devices/hubs.md#unconfirmed-points).
- Unconfirmed: what the next schedule of a valve stands for, whether the boost
  and hold times of a KE110 are the ends of a running boost or hold (they hold
  past times while none runs), and how summer mode behaves on a KE110, on a
  KE100 on firmware older than 2.15.0, and together with the frost protection:
  these entities are read-only, and disabled by default. The diagnostics of a
  valve during a boost, a hold and summer mode would confirm them.
  Details: [KE110 radiator valve](../devices/hub-children.md#ke110-thermostatic-radiator-valve)
  and [summer mode](../devices/hub-children.md#summer-mode).
- Unconfirmed: whether an H110 relays a radiator valve, an S210 and an S220 as
  it relays motion, contact, temperature and humidity sensors and an S200D, and
  whether an H500 lists buttons, switches or valves in its child list, as it
  lists a T100. TP-Link states that the H500 takes the S210, the S220 and the
  smart buttons, and that a KE100 needs a KH100, although an H100 pairs one all
  the same. The diagnostics of each of these hubs with such devices paired would
  confirm them.
  Details: [unconfirmed points of the smart hubs](../devices/hubs.md#unconfirmed-points)
  and [H500](../devices/camera-hubs.md#h500).
- Unconfirmed: the password form and the port of the SPAKE2+ login of an H100
  on firmware 1.7.10, and the port of that login on an H110 on 1.5.4 (80
  expected for both, as on a KH100 on 1.8.0). The login itself is known on each
  of these hubs, and the H110 asks for the password unchanged. Also
  unconfirmed: the whole login of a D100C chime on firmware 1.3.1 and of an
  H110C on 1.4.4, which announce it. A capture of the login of each of these
  devices, from the search of its login scheme on, would confirm them.
  Details: [login of the smart hubs](../protocols/tpap.md#where-tpap-applies)
  and
  [identification again after a firmware update](../protocols/discovery.md#identification-again-after-a-firmware-update).
- Unconfirmed: whether a camera hub that refuses the read of the cameras on
  your Wi-Fi as a request it does not know answers it later on the same
  firmware: such a hub is only asked again once the entry connects to it
  anew or the firmware of the hub changes. The diagnostics of such a hub
  after a reload, some days later, would tell.
  Details: [cameras listed apart](../devices/camera-hubs.md#cameras-listed-apart-getgeneraldevicelist).
- Unconfirmed: how a camera hub takes the devices its pairing search found
  (the integration sends it the list of the devices found alone, where a
  smart hub is sent back the whole answer of its search with the devices
  found in its list), the categories its search requests expect, and which
  device families it searches for beyond the categories it lists as
  accepted (`ipcamera`, `subg.trigger` and `subg.plugswitch` on an H500 on
  firmware 1.3.18). A pairing made with *Pair new device* on a camera hub,
  with debug logging on, would confirm them.
  Details: [pairing sequence](../devices/hubs.md#pairing-sequence) and
  [pairing on a camera hub](../devices/camera-hubs.md#pairing-and-unpairing).
- Unconfirmed: how soon a hub lists a device as offline once it stopped
  answering. A T100 without its battery stayed listed as within reach for at
  least 13 hours, and a T310 for more than two; TP-Link gives two hours in
  theory for a T310 or a T315 in the Tapo app. The time a hub takes to list a
  device offline once its battery is out would tell.
  Details: [availability of a paired device](../devices/hub-children.md#availability).

## Helping confirm device behaviours

Reports from owners of these devices are welcome, with the diagnostics
attached. The points listed under
[Behaviours not confirmed on real devices](#behaviours-not-confirmed-on-real-devices)
can be confirmed with captures from real devices, without any new code.
Enable debug logging (see [Debug logs](troubleshooting.md#debug-logs)), do
one of the following, then download the diagnostics of the entry and the
log, and attach both to your report (see
[Reporting a problem](troubleshooting.md#reporting-a-problem)):

- play the live video of a camera in the browsers you have, at home and away,
  and tell the model, the browser, whether there is sound and how far behind it
  runs;
- show the live video of a camera other than a C110, C200, C216, C225 or C260
  and switch its *Privacy mode* on, then off;
- install from Home Assistant a firmware offered to a camera other than a C260;
- walk past a camera other than a C260 for half a minute, then download the
  diagnostics of its entry at once;
- enable the *Comfort* event and the comfort sensors of a temperature and
  humidity sensor, and wait for an alert of an air too humid, too hot or too
  cold;
- pair a new device with *Pair new device* on a camera hub;
- unpair a camera from its hub in the Tapo app and pair it again, and
  download the diagnostics of the hub before and after;
- on a hub that lists cameras not added on their own, download the
  diagnostics of the hub half an hour after its setup, and tell which of its
  cameras were offered under *Discovered*;
- put a radiator valve in summer mode in the Tapo app; start a boost or a
  hold on a KE110;
- change the temperature unit of a sensor paired with a camera hub, enable
  and switch the LED of an S210 or S220, enable the minimum and maximum
  temperatures of a radiator valve and set them to the ends of their range
  (5 and 30 °C), or restart a paired device;
- take the battery out of a paired device and note how long the hub takes
  to list it as offline;
- press a doorbell, then download the diagnostics of its entry at once and
  again a minute later, so that its last alarm shows whether it reports a press;
- press a D130, a D210 or a D225 while no chime and no hub is paired with it,
  and tell whether its *Doorbell* event fires at once;
- press *Synchronize clock* on a camera or doorbell during daylight saving
  time, and compare the time written on its picture with the time of Home
  Assistant before and after.
