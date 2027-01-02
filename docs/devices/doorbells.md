# Doorbells

This document covers the Tapo video doorbells: every device that announces
the family `SMART.TAPODOORBELL`, or the model of a doorbell with the family
of the cameras (see
[Telling a doorbell from a camera](#telling-a-doorbell-from-a-camera)).
These include the mains powered D130, the battery models (TD20, TD21, D205,
D210, D230) and the hybrid models that run either on their battery or on the
doorbell wiring (D225, D235, D260, TD25). A doorbell is a camera first:
everything [cameras/README.md](cameras/README.md) and the documents next to
it say about video, detections, alarm, image, storage and system settings
applies to a doorbell too. This document only describes what a doorbell adds
to a camera:

- the press of the button and how it reaches Home Assistant;
- the quick responses (pre-recorded messages);
- the chimes a doorbell rings, and its own chime settings;
- the doorbell night vision mode, the LED with its automatic state;
- the wake-up setting of battery doorbells;
- battery doorbells paired with a camera hub (H200, H500).

The chime as a device of its own (D100C) is described in
[chimes.md](chimes.md), the battery and power behaviour shared with battery
cameras in [cameras/power.md](cameras/power.md), and the camera hubs (H200,
H500) in [camera-hubs.md](camera-hubs.md).

## Models

The table lists the doorbell models this documentation has data about, each
with its status in the integration.

| Model | Power | Reached | Live video (RTSP) and ONVIF | Status |
|---|---|---|---|---|
| D130 | Mains (doorbell wiring) | Directly, on the local network | Yes | Supported |
| D225 | Hybrid: battery, or doorbell wiring | Directly | RTSP only when it runs on the wiring, with the jumper cable, and is kept awake; ONVIF seen on firmware 1.2.2 (see [Hybrid doorbells](#hybrid-doorbells)) | Supported |
| D235 | Hybrid: battery, or doorbell wiring | Directly | RTSP only when it runs on the wiring, with the jumper cable, and is kept awake (from firmware 1.1.14 on); Unconfirmed: ONVIF | Supported |
| TD25 | Hybrid: battery, or doorbell wiring | Directly | RTSP as the D235 according to TP-Link; Unconfirmed: ONVIF | Supported, from its model alone: no answer of it was seen |
| D260 | Hybrid: battery, or doorbell wiring | Directly | Unconfirmed: only when it runs on the wiring and is kept awake | Supported |
| D205 | Battery (an adapter or a solar panel can feed it) | Directly | No (TCP port 554 closed on firmware 1.2.8) | Supported, as a battery doorbell |
| D210 | Battery | Directly | No | Supported, as a battery doorbell |
| TD21 | Battery | Directly (it works without a hub) | No | Supported, as a battery doorbell |
| TD20 | Battery (seen on firmware 1.2.6) | Directly | Unconfirmed | Supported, as a battery doorbell |
| D230 | Battery | Through an H200 or H500 camera hub | No | Supported, as a child of the hub |
| KD110 (Kasa doorbell) | Unconfirmed | Directly. Unconfirmed: on TCP port 19443, with a protocol other than the camera dialect (see [cameras/README.md](cameras/README.md#related-kasa-devices-on-port-19443)) | Not known | Not supported |

"Supported" means that the integration identifies the device as a doorbell
and creates its entities from what the device answers: a model the table
does not name is handled the same way when it announces the
`SMART.TAPODOORBELL` family or has the model of a doorbell. No family,
dialect or control channel is known for the KD110, and the integration does
not drive it: its identification ends as described for the
[Kasa cameras of the first generation](cameras/README.md#status-of-the-first-generation).

The D205 and the TD20 are battery doorbells (the TD20 reports `power`
`BATTERY` and the avatar `camera d205`). TP-Link states that the D225, the
D235 and the TD25 run either on their battery or on the doorbell wiring. The
D225 of the test data of this repository (firmware 1.1.9) reports no battery
member and lists no `battery` component, like a mains powered doorbell.

## Identification

A doorbell is identified like a camera (see
[../protocols/discovery.md](../protocols/discovery.md) and
[cameras/README.md](cameras/README.md)):

- it answers the discovery datagram on UDP port 20002 (and, while asleep,
  on UDP port 20004 for battery models) with `device_type`
  `SMART.TAPODOORBELL`;
- it speaks the camera dialect over HTTPS on TCP port 443, with the login
  schemes described in [../protocols/transports.md](../protocols/transports.md)
  and [../protocols/tpap.md](../protocols/tpap.md);
- `getDeviceInfo` answers `device_info.basic_info` with `device_type`
  `SMART.TAPODOORBELL`, `device_model` (for example `D225`),
  `hw_version` and `sw_version`.

A doorbell paired with a hub is identified by its entry in the list of the
hub, which can give it the family of the cameras.

### Telling a doorbell from a camera

The family is not enough: an H200 lists a D230 of hardware 1.0 as
`SMART.IPCAMERA`, like a camera, and a D230 of hardware 1.20 as
`SMART.TAPODOORBELL`.

| Device | Hardware | Firmware | Hub firmware | `device_type` | `device_model` | `dev_name` |
|---|---|---|---|---|---|---|
| D230 | 1.0 | 1.1.16 | H200 on 1.3.3 | `SMART.IPCAMERA` | `D230` | `Tapo Smart Doorbell` |
| D230 | 1.0 | 1.1.17 | H200 on 1.3.6 | `SMART.IPCAMERA` | `D230` | `Tapo Smart Doorbell` |
| D230 | 1.20 | 1.1.19 | H200 on 1.3.6 | `SMART.TAPODOORBELL` | `D230` | `Tapo Smart Doorbell` |
| C420 | 1.0 | 1.2.14 | H200 on 1.2.23 | `SMART.IPCAMERA` | `C420` | `Tapo Smart Camera` |
| C420 | 1.0 | 1.2.17 | H200 on 1.3.0 and 1.3.6 | `SMART.IPCAMERA` | `C420` | `Tapo Smart Camera` |

What the device and the lists of its hub give, and what it is worth to tell
a doorbell:

| Source | Where | Worth |
|---|---|---|
| `device_type` | Identity of the device, both lists of a hub | `SMART.TAPODOORBELL` is always a doorbell; `SMART.IPCAMERA` can be one. |
| `device_model` | Identity of the device, both lists of a hub | Always tells. The doorbells are D, TD or TDB and a number (`D130`, `D230`, `D235`, `TD20`, `TD21`, `TDB21`); every series of cameras has a C before the number (`C420`, `C246D`, `TC70`, `TCB82`). |
| `dev_name` | Child list of a hub only | Tells for a D230, but neither the identity nor the list of cameras apart (`getGeneralDeviceList`) has it. |
| `category` | Both lists of a hub | `camera` or `ipcamera`, for a doorbell and a camera alike. |
| `avatar`, `alias` | Lists of a hub | Chosen in the app by the user. |
| Component `ring` | `getAppComponentList` of the device | Listed by the D130, D230 and TD21 and by no camera seen, but it is another request to the device, which a battery doorbell may not answer. |

The integration takes for a doorbell a device of the camera dialect whose
family contains `DOORBELL` or whose model is D, TD or TDB and a number. The
rule is the same for a device reached directly, for an entry of the child
list of a hub and for an entry of its list of cameras apart.

Unconfirmed: whether the hardware or the firmware decides the family of a
D230, which the entry of one of hardware 1.0 on firmware 1.1.19 or later
would tell; the family a D230 of hardware 1.0 gives in its own
`getDeviceInfo`; and that an H500, or a list of cameras apart, ever lists a
doorbell with the family of the cameras.

In the integration, `custom_components/tapo_kasa/client/probe.py` lists
`SMART.IPCAMERA` and `SMART.TAPODOORBELL` in `CAMERA_FAMILIES`, so a
doorbell is always driven in the camera dialect, whichever of them it
announces. `device_kind()` in
`custom_components/tapo_kasa/client/device.py` returns
`TapoKasaDeviceKind.DOORBELL` with the rule above (`_DOORBELL_MODEL` for the
model), and `LENSED_KINDS` in the same package groups doorbells with
cameras: every read and entity that a camera gets is also offered to a
doorbell, and kept only when the doorbell answers it (see
[../integration/architecture.md](../integration/architecture.md)). Only the
press of the button depends on the kind: a doorbell taken for a camera gets
no press event, and its presses can be given to another doorbell of the same
hub.

The integration finds new devices through DHCP only, by host name
(`dhcp` in `custom_components/tapo_kasa/manifest.json`: `c###…_…`,
`d###…_…`, `tc##…_…`, `td##…_…`, `h[2-9]##…_…`, `h1…` and `kh1…` with
their MAC ranges, and devices already registered). The `td##…_…` pattern
covers the TD series. Unconfirmed: a TD20 or TD21 announces a host name
that starts with `td`, two digits and an underscore; a DHCP request of such
a doorbell would confirm it. A doorbell announced over DHCP that suspended
its logins, turns local applications away or is not supported ends the
flow at once.

## Components specific to doorbells

The component list a doorbell negotiates (`getAppComponentList`, see
[../reference/smart-components.md](../reference/smart-components.md))
contains, beyond the camera components, the following ones. Versions are
the ones observed; a dash means the model did not list the component.

| Component | D130 | TD21 | D225 (test data) | D230 (behind H200) | Meaning |
|---|---|---|---|---|---|
| `ring` | 3 | 4 | 3 | 1 | The doorbell has a ring (button press) feature, with the `getRingStatus` read |
| `chimeCtrl` | 1 | 2 | 1 | – | The doorbell drives a chime: chimes paired with it, chime ring plan |
| `quickResponse` | 1 | 3 | 1 | 2 | Pre-recorded messages the doorbell plays on demand |
| `doorbellNightVision` | – | 1 | – | 1 | The `dbl_night_vision` night vision mode |
| `led` | 2 | 2 | 2 | 1 | LED setting; version 2 accepts the `auto` value |
| `wakeUp` | – | 2 | – | 1 | Wake-up trigger of a battery doorbell (press only, or detections too) |
| `pir` | – | 3 | – | 1 | Passive infrared sensor that wakes a battery doorbell |
| `clips` | – | 2 | – | 1 | Clip length, pre-record buffer and retrigger time of a battery doorbell |
| `packageDetection` | 3 | – | 3 | 3 | Package delivered or picked up |
| `antiTheft` | – | 3 | – | 3 | Anti-theft alarm of a battery device |
| `noHubBatteryCam` | – | listed | – | – | A battery device that works without a hub: listed by the D205, the hybrid D235 and the C460. The integration does not read it |
| `existingChime` | – | – | – | – | Listed by a D235 on firmware 1.2.2 (version 1): expected to carry the chime type setting of a wired doorbell (see [Chimes a doorbell rings](#chimes-a-doorbell-rings)). The integration does not read it |
| `batCam…` components | – | – | – | listed | Battery camera features of a hub child |

The camera dialect does not strictly gate its methods with these
components: a D130 answers `getAlertConfig` although it does not list the
`alert` component. The integration therefore sends most reads to every
lensed device and prunes the ones a device refuses (see
[../integration/architecture.md](../integration/architecture.md)).

## The press of the button

A press of the doorbell button reaches the local network in two ways, and
the integration uses both. Neither is a request the integration sends to
learn about the press as it happens: the doorbell has no local push
subscription for its button, and its ONVIF events (see
[../protocols/events.md](../protocols/events.md)) carry detections, not the
press. A doorbell with a memory card also keeps the press in the index of
its recordings, which the integration does not read
([Recording index](#recording-index)).

### Ring announcement on UDP port 20005

When a doorbell is rung, a UDP datagram is sent to port 20005 of the local
network, so that the chimes paired with the doorbell can ring: TP-Link lists
the port as "Chime local control". Its facts:

| Fact | Value |
|---|---|
| Transport | UDP, IPv4, destination port 20005 |
| Sender | A doorbell on the Wi-Fi sends it itself, from its own address (D130, D205, D225, D235, D260), even when what it rings is a hub (a D260 with an H100) or when a camera hub is there (a D235 in a home with an H500). An H200 sends it, from the address of the hub, for a D230, which has no address on the LAN and reaches it only through its hub. Unconfirmed: who sends it for a D230 paired with an H500, and whether an H200 also sends it for a doorbell on the Wi-Fi |
| Content | 147 bytes sent from UDP port 20006: a 16-byte header starting `01 00 00 01` with the length of the rest (`00 83`, 131), then 131 bytes that are not documented; the source address and the arrival are enough to tell that a ring happened |
| Condition | A chime (D100C) or a hub that can ring is paired with the doorbell (below) |
| Repetitions | One datagram per press on a D235, three on a D130 (captured behind a tagged VLAN, so copies made by the network equipment are not excluded) |
| IP time to live | 255 on a D235, 64 on a D130 |

A doorbell with nothing to ring announces nothing, wherever both cases were
compared. A D235 sent its first datagram as soon as a chime was added to it
in the Tapo app, a D205 was heard only once a chime was paired with it, and
a D260 on firmware 1.6.8, kept awake on the doorbell wiring with an empty
list of chimes, only once an H100 was. The chime can be unplugged afterwards
(D235), and the datagram goes out even when the chime itself stays silent
(D205). Two D205 on firmware 1.2.8 with nothing paired sent none on a press,
and a TD20 on firmware 1.2.6 with an empty list of chimes is not heard
either. One of these D205 had been heard three weeks before, also with
nothing known to be paired (its firmware at that time is not known), so the
announcements of such a doorbell can stop; pairing an H100 brought back those
of another silent doorbell, whose model is not known. The Tapo app still gets
every press, through the vendor cloud, whatever is paired. Unconfirmed: that a
D130, a D210 and a D225 need a paired chime too; a capture of a press on one
with nothing paired would tell.

Unconfirmed: why a D205 on firmware 1.2.3 and a D225 on firmware 1.2.2 sent
nothing on a press, while other D205 and D225 are heard and a D235 on the
same build as that D225 announces its presses; what these two had paired is
not known, and a packet capture of a press before and after a chime is
paired would tell.

The datagram is a limited broadcast, to 255.255.255.255 and the Ethernet
broadcast address: it stays on the network segment (and VLAN) of the
doorbell or hub, and reaches Home Assistant only when it has an interface
on that segment or a relay forwards it. Unconfirmed: whether a mechanical
or digital chime wired to the doorbell also makes the doorbell send the
datagram; a packet capture of a press on a doorbell without any paired
Tapo device would confirm it.

Unconfirmed: that only a press sends a datagram to this port, and that every
press does. The silent hours of a chime may hold the announcement back, and
other messages to the chime, such as a call answered or a chime removed, may
use the same port. Since the integration never reads the content, a call
answered more than 2 seconds after the press would then be taken for a
second ring. A capture of a whole visit, the answer included, and of a press
during the silent hours would tell.

#### Announcements while the doorbell or its hub does not answer

The announcement needs neither a session with the doorbell nor a request
from Home Assistant. What is known of a press while the doorbell, its hub or
the network is in trouble:

| State | Is the press announced? |
|---|---|
| Battery doorbell asleep | Unconfirmed: yes. A D205 runs on its battery and sleeps most of the time (one that was idle answered about one ping in thirty), and is heard once a chime is paired. The datagram of a D235 has the time to live (255) of the discovery answers a C460 gives asleep, while the awake system of that camera sends with 64: the part of the doorbell that stays awake probably sends the announcement. No datagram of a doorbell known to be asleep was captured, and the delay after the press was never measured |
| No Internet access, or vendor cloud down | Unconfirmed: yes. TP-Link states that the chime of a D130, D210, D225, D235 or TD25 still rings while the doorbell is offline in the Tapo app, as long as it is connected to the Wi-Fi, and a D225 without Internet access does ring its chime. The datagram itself was not captured in that state |
| Login refused, suspended or busy | Unconfirmed: yes. Programs that never log in to the doorbell receive the announcements of a D235 and a D130 |
| Doorbell frozen | It can be lost: a D235 on firmware 1.2.1 that no longer answered in the Tapo app rang by itself on a press but not on its chime, until it was restarted |
| Doorbell off, out of battery or off the Wi-Fi | No: TP-Link states that the chime does not ring then, and that it rings again once the doorbell is back on the Wi-Fi, even without Internet access. No announcement of a press missed meanwhile is known |
| Doorbell on the Wi-Fi, its hub silent or restarting | Unconfirmed: yes, since the doorbell sends the announcement itself |
| D230, its hub cut off from the vendor cloud | Unconfirmed: yes. TP-Link states that an H200 still rings for a D230 that is offline in the Tapo app, and an H200 offline with its doorbell did; this is the sound of the hub, not the datagram |
| D230, its H200 off or restarting | No: nothing else speaks for the doorbell. An automatic restart takes an H200 off the network for about one minute; a restart of an H500 takes about two |
| D230, its hub on the network but not answering requests | Unconfirmed. An H200 on firmware 1.7.7 that was often offline rang about 10 minutes late, or not at all |

A press on a doorbell of each kind, with its requests failing and a packet
capture of UDP port 20005 running, would confirm the unconfirmed rows.

#### A chime that rings while Home Assistant hears nothing

A chime that rings does not prove that the datagram reached Home Assistant:
TP-Link states that a Tapo chime gets its signal from the local network or
from the vendor cloud, and that it also works on another network than the
doorbell. The causes to look for:

- the doorbell or the hub is on another VLAN, guest network or network
  segment, or the access point filters broadcasts;
- the frame reaches Home Assistant with a VLAN tag the system has no
  interface for: a packet capture shows it, and no program receives it (seen
  with a D130);
- another program holds UDP port 20005 (see [Listener](#listener));
- the config entry is not loaded: the address of the doorbell is registered
  once the setup succeeded, so after a restart of Home Assistant no press is
  heard until the doorbell, or its hub, lets the setup through;
- the datagram comes from another address than the host of a config entry:
  the address of the doorbell changed, or the doorbell sends its
  announcement itself while only the entry of its hub exists;
- Unconfirmed: the doorbell is connected to the Wi-Fi of an H200 or an H500
  rather than to the router. TP-Link states that a doorbell set up for this
  "Wi-Fi Backup" goes by itself to the stronger signal; whether its
  broadcast then reaches the rest of the network is not known.

The reverse also happens: a D235 of hardware 2 on firmware 1.2.5 leaves its
paired D100C silent; whether it sends the datagram is not known.

### Last alarm read

A doorbell keeps the type and the time of its last alarm:

| Request | Answer |
|---|---|
| `getLastAlarmInfo` with `{"system":{"name":["last_alarm_info"]}}` | `system.last_alarm_info` with `last_alarm_type` (text) and `last_alarm_time` (Unix time in seconds, as a string or a number; `"0"` or an empty string, with an empty type, when there is none) |

`last_alarm_type` names what triggered the last alarm, coarsely: `motion` is
the only value seen, also on cameras that recognise more (a C545D reports a
person as `motion`, a C840 every alarm). The integration takes `ring` and
`doorbell` (compared in lower case) as the values of a press, but no
doorbell was seen to report one:

- on one D130 (firmware not known), read within seconds of each of three
  presses, the type stayed `motion` and the time did not move;
- a D210 on battery does not update its last alarm in this read, and its
  answer on UDP port 20004 carries a new one only now and then, so such a
  doorbell can only be followed through its announcements;
- a D230 behind an H200 answers the read; what it holds after a press is not
  known.

Unconfirmed: whether the last alarm of a D130 changes later than a few
seconds after the press, and what the other doorbells report for one; the
`last_alarm_info` of a doorbell read right after a press, then a minute
later, would confirm it.

The integration sends this read (`LAST_ALARM` in
`custom_components/tapo_kasa/client/catalog.py`) at each refresh to the
cameras and doorbells that list the `detection` component. Besides the
event entity described below, the time is shown by the `last_alert`
timestamp sensor ("Last alert") of `custom_components/tapo_kasa/sensor.py`,
whatever the type of the alarm; `0` or an empty string leave it unknown.

### Recording index

A doorbell with a memory card also lists each press in the index of its
recordings, read with `searchDetectionList` like the detections of a camera
(request, paging and event types in
[cameras/detection.md](cameras/detection.md#recording-index)). On a D205 on
firmware 1.2.8, which sends no ring announcement without a hub, a press is
an item with `alarm_type` 17 (doorbell call missed) or 18 (doorbell call
answered), whose `events_1` mask holds type 10 (doorbell ring) and that
type, next to the motion or person the doorbell saw (`events_1` 66050 for a
missed call with motion). The item appears within about a minute of the
press, once the clip is written, and spans about 30 seconds from its
`start_time` to its `end_time`. The index is empty until the card holds a
first recording, and the read then fails with `-71105`
(`PLAYBACK_SEARCH_FAILED`) or `-71114` (`STORAGE_NOT_EXIST`). The start time
of an item can move by about one second from one read to the next, so two
items whose start times are less than about 2 seconds apart are one press.
On an H500 on firmware 1.3.20 with two TD21, an item of type 17 in the index
of the hub was checked against a real press.

Not implemented: the integration does not send `searchDetectionList`, so it
does not learn presses from the index.

### Wake-up of a battery doorbell

A sleeping battery doorbell keeps answering the discovery datagram on UDP
port 20004 with a `sleep` member (see
[cameras/power.md](cameras/power.md)). On a D210, `sleep` turned false when
the doorbell woke for a press or a detection, depending on its wake-up
setting (below). This tells that the doorbell woke up, not why.

## How the integration reports a press

Implemented. The integration turns a press into an `event` entity, and
combines the announcement and the last alarm so that a press is reported
once, as soon as possible, whatever reached Home Assistant first.

### Listener

`custom_components/tapo_kasa/client/ring.py` holds the listener:

- one UDP socket per Home Assistant process, bound to `0.0.0.0` on port
  `RING_PORT` (20005), IPv4 only, with `SO_REUSEPORT` wherever the system
  has that option (`reuse_port=hasattr(socket, "SO_REUSEPORT")`), opened at
  the first registration and closed at the last; a system that refuses the
  option on the socket, a port another socket holds without the option, or
  any other refusal of the bind raises `TapoKasaConnectionError`;
- each datagram is dispatched by its source address only; its payload is
  never read, kept nor logged;
- datagrams from one source closer than `RING_DEBOUNCE` (2 seconds) to the
  previous one are one ring, such as the three a D130 sends for a press;
- a host name is resolved to an IPv4 address once, at registration;
- a socket closed by an error withdraws every registration, and tells each
  config entry so that it registers its host again.

`custom_components/tapo_kasa/rings.py` registers the host of a config entry
while that entry holds doorbells: a doorbell reached directly, or a camera
hub (H200, H500) with doorbell children. A doorbell a hub lists apart from
its child list does not count, since the hub relays nothing to it, and
neither does a doorbell another entry owns, such as one that has a config
entry of its own: the entry of the hub only holds a place for it, reads
nothing of it and fires nothing (see
[camera-hubs.md](camera-hubs.md#one-device-per-product)). Since a hub pairs
and unpairs doorbells, and leaves them to their own entries or takes them
back, while the entry runs, the registration follows them: it is made when
the first doorbell comes and withdrawn when the last one leaves or the entry
unloads. When the port cannot be bound (another program holds it) or the
host cannot be resolved, the setup does not fail: a warning is logged by the
first entry that fails, and not again while an entry fails ("Doorbell rings
cannot be received on UDP port 20005, they may come late or be missed"), and
the entry tries again every 30 seconds (`_RETRY_DELAY`), or at the next
change of its devices when that comes first. It does the same once the
socket is lost. Once no entry fails any more, the registration that
succeeded last logs it at info level ("Doorbell rings are received again on
UDP port 20005"). Meanwhile a ring is only learned from the last alarm its
doorbell reports at a refresh: it is missed when another alarm followed it
before that refresh, or when the doorbell does not keep its presses there
(see [Last alarm read](#last-alarm-read)). The listener stops when Home
Assistant stops, and rings that arrive while the entry is not loaded are
dropped.

Since the announcement is a limited broadcast, the system hands each
datagram to every socket bound to the port with `SO_REUSEPORT`, so programs
that all bind it with that option each receive every ring. The socket of
the integration is bound that way and shares the port with the other
listeners of the host, such as an integration or add-on that receives
doorbell rings as well: both receive every ring. A program that binds the
port without the option keeps it to itself; the bind of the integration
then fails as described above. A datagram sent to the host alone, rather
than broadcast, would reach only one socket of such a group, which is why
the integration keeps a single socket for all its devices.

What a ring announcement does depends on where it comes from:

| Source | Action |
|---|---|
| A doorbell reached directly | The ring is reported on that doorbell at once |
| A hub that pairs one doorbell, which the entry of the hub holds | The ring is reported on that doorbell at once |
| A hub that pairs several doorbells, whichever entry holds each | The datagram does not tell which doorbell rang: the integration reads each doorbell the entry of the hub holds at once, one after the other (`async_refresh`, even within the cooldown of a refresh asked for just before), and the ring is reported on the doorbell whose last alarm shows a new press; the ring of a doorbell another entry holds fires none of them, and that entry learns it from the last alarm of its doorbell at its next refresh, unless the doorbell announces it itself. One round of reads runs at a time per entry; the announcements that arrive during a round have the doorbells read once more when it ends |

When the failed refreshes of the hub left its doorbells unavailable, the hub
is read first: they stay so until it answers, whatever their own reads tell.

When the reads that follow an announcement fire no ring, while every doorbell
the device pairs is held by the entry, was read by a refresh that succeeded
and has its ring entity, the ring is lost: the last alarm of the doorbell that
rang does not report it. A warning names the device and its doorbells by name
and model, never by address ("Ring announced by %s is lost: none of its
doorbells (%s) reports it as its last alarm"), once per loaded entry. When a
read failed, the hub still fails, or a doorbell has no ring entity (as when
the user disabled it), nothing tells that the ring is lost, and only a debug
message is logged ("Ring announced by %s not found: %s could not report it").
Nothing is logged when a doorbell another entry holds may be the one that
rang.

The ring is passed on through the dispatcher signal
`tapo_kasa_ring_<scope>` (`ring_signal`), and a ring entity that fires the
ring its last alarm reports tells it back through
`tapo_kasa_ring_fired_<scope>` (`ring_fired_signal`), from which the reads
that follow an announcement of a hub learn which doorbell rang. The scope
(`entry_scope` in `custom_components/tapo_kasa/issues.py`) is the id of the
config entry for a doorbell reached directly, and
`<entry id>-<16 hexadecimal digits>` for a doorbell of a hub, the digits
being the first ones of the SHA-256 of `<entry id>_<device_id>`. It names
the doorbell within its entry, never the product, so a signal meant for the
entry of the doorbell never reaches the entity of the hub, nor the reverse.

### Doorbell with an entry of its own and a hub

A doorbell paired with an H200, or listed apart by an H500, can also have a
config entry of its own. It is one device in Home Assistant, and one entry
owns it at a time: one press fires one event, on the ring entity the owner
provides (see
[camera-hubs.md](camera-hubs.md#which-entry-owns-the-device)).

| Owner of the doorbell | Who fires the press | How the press is learned |
|---|---|---|
| Its own entry | The ring entity of its own entry | The datagram the doorbell sends itself, at once, and its last alarm at each refresh of its own entry. A datagram the hub sends for it comes from the address of the hub: it reaches the entry of the hub alone, which reads the other doorbells it holds, if any, and fires nothing for this one |
| The hub that pairs it, because it has no entry of its own, a disabled one, or one the hub has taken over from (see [camera-hubs.md](camera-hubs.md#relayed-takeover)) | The ring entity of the entry of the hub | The datagram of the hub and the last alarm relayed by it, as in the table above |
| The hub that lists it apart | None: the hub relays nothing to it, and the device has no ring entity from that entry | – |

Whichever entry provides it, the ring entity has the unique id
`<device key>_doorbell` and keeps its registry entry, so the automations
that use it keep working when the owner changes (see
[../integration/architecture.md](../integration/architecture.md#entities-through-a-change-of-provider)).
The last alarm the new owner reads first is history and fires nothing.

### Event entity

`custom_components/tapo_kasa/event.py` describes one entity per doorbell
(`RINGS`, entity class `TapoKasaRingEvent`):

| Key | Translation key | Name | Device class | Event types | Created when |
|---|---|---|---|---|---|
| `doorbell` | `doorbell` | Doorbell | `EventDeviceClass.DOORBELL` | `ring` (`DoorbellEventType.RING`), shown as "Ring" | the device is a doorbell (`_is_doorbell`) |

The entity follows the last alarm of the doorbell at each refresh and
listens to the ring signal. Its rules (`_apply`):

- the first last alarm it sees is history and fires nothing;
- only a change of `last_alarm_time` is a new alarm, an earlier time
  included, since a clock set back must not hide later presses;
- an alarm whose type is not `ring` or `doorbell` fires nothing;
- a press already reported by an announcement is not reported again when
  the last alarm shows it;
- an announcement less than 2 seconds (`_SAME_RING`) after a press learned
  from the last alarm is the same press;
- a press learned from the last alarm fires when a read shows it, however
  old it is;
- `last_alarm_time` `0` or an empty string is no alarm whatever its type,
  and a time that is negative or past any date (`LATEST_TIMESTAMP`) is
  unreadable and changes nothing;
- every ring carries the time of the press as the attribute `alarm_time`
  (`ATTR_ALARM_TIME` in `custom_components/tapo_kasa/const.py`, shown as
  "Ring time"), in ISO 8601 to the second, in UTC: the time the
  announcement arrived for an announced ring, and the `last_alarm_time` of
  the doorbell for a ring learned from the last alarm, so that an
  automation tells a ring read late from one that is happening.

`PARALLEL_UPDATES` is 0 on this platform: the entity only reads.

An automation ignores what an unavailable entity becomes: the doorbell
triggers of Home Assistant skip a change from `unavailable`, and a state
trigger usually excludes it. A ring is therefore fired on an entity shown as
available, apart from the two cases listed under the limitations below:

- the announcements do not depend on the readings of the doorbell, so the
  entity stays available while the readings fail, as long as an announcement
  rings it at once (`rings_announced`): the device of its entry is registered
  with the listener, and is or pairs no other doorbell;
- it is unavailable with its doorbell in every other case: the port cannot be
  opened or was lost, the hub pairs several doorbells, the hub lists the
  doorbell out of reach, or another device took the address of the doorbell;
- a new ring the last alarm reports while the entity is unavailable waits for
  the entity to be available again, as a paired doorbell only is once its hub
  was read as well, or once an announcement rings it at once.

The state of the entity is written first, then the ring.

Limitations:

- The entity of a doorbell that lost its power stays available while its
  announcements can be received: nothing tells a doorbell that is off from
  one whose readings fail. The other entities of the doorbell are
  unavailable.
- A ring announced while the hub lists its doorbell out of reach, or from an
  address another device took, is fired on an unavailable entity: it is
  recorded, and starts no automation. TP-Link states that an H200 still
  rings for a doorbell the Tapo app shows offline. Unconfirmed: whether the
  hub then lists that doorbell out of reach, and announces the ring; the
  list of the hub and a packet capture of a press in that state would tell.
- When a ring was announced while the doorbell did not answer, and the
  announcement of a later press was lost before the doorbell was read again,
  that later press is not reported: the last alarm read then is taken for the
  ring already announced, since the clock of a doorbell cannot tell them apart.
- A doorbell whose firmware does not report presses in its last alarm, and
  that shares a camera hub with another doorbell, loses its presses: the
  integration cannot tell which doorbell rang. When none of the reads that
  follow an announcement of the hub shows a press, the announcement is
  dropped, with the warning described above.
- A doorbell that sends no announcement (nothing paired, see above) is only
  followed through its last alarm, and no doorbell was seen to keep a press
  there (see [Last alarm read](#last-alarm-read)): expect its presses to be
  missed. One whose last alarm does tell a press has it reported at the next
  refresh: up to 30 seconds later on a mains powered doorbell, up to 10
  minutes later on a battery doorbell (see
  [cameras/power.md](cameras/power.md)), and later still after failed
  refreshes; the `alarm_time` attribute of the event tells when the press
  happened. The doorbell keeps a single last alarm: a press followed by an
  alarm of another type, such as `motion`, before that refresh is missed.
- A Home Assistant installation that cannot receive UDP datagrams from the
  doorbell (another network segment or VLAN without a relay of the
  broadcast, a container without host networking) has the last alarm only,
  with the same limits.
- Any host of the local network can send a datagram from the address of a
  doorbell: a reported press is a hint for automations, never a proof that
  someone is at the door.

## Quick responses

A quick response is a short pre-recorded message the doorbell plays
through its speaker, for example "Please wait" or "Leave it at the door".
The list is managed in the Tapo app; the doorbell only reports it and plays
one entry on demand.

| Request | Parameters | Answer or effect |
|---|---|---|
| `getQuickRespList` | `{"quick_response":{"table":["quick_resp_audio"]}}` or `{"quick_response":{}}` | `quick_response.quick_resp_audio`: a list whose entries are objects `{"file_N":{"id":..,"name":<text>,"index":<text>,"duration":<text>,"read_only":<text>}}` (below) |
| `playQuickResp` | `{"quick_response":{"play_quick_resp_audio":{"id":<id>,"force":"force"}}}` | The doorbell plays the message at once; `force` interrupts what it plays already |
| `stopQuickResp` | `{"quick_response":{"stop_quick_resp_audio":{}}}` | The doorbell stops the message it plays (a D205 on firmware 1.2.8) |
| `getQuickRespCapability` | `{"quick_response":{"name":["capability"]}}` | `usr_def_audio_support`, `usr_def_start_id` (13184 on a D205 on firmware 1.2.8), `usr_def_audio_max_num` (5) and `usr_def_audio_max_duration` (15 seconds): the messages that can be recorded in the Tapo app |

The two forms of `getQuickRespList` are not answered alike: a D230 answers
`{"quick_response":{}}` with the list, while a TD20 on firmware 1.2.6 and a
D205 on firmware 1.2.8 answer it with an empty `quick_response` section,
and the D205 gives the list to the `table` form, which the Tapo app sends.
Each entry is wrapped in an object `file_N`, N counting from 1, and holds:

| Member | JSON type | Meaning |
|---|---|---|
| `id` | text on a D230, number on a D205 on firmware 1.2.8 | Identifier of the message: 13056 and up for the messages built into the firmware (13056 to 13060 on a D205), 13184 and up for the messages recorded in the Tapo app |
| `name` | text | Name of the message |
| `index` | text | Position of the message in the list, from `"1"` |
| `duration` | text | Length of the message in milliseconds |
| `read_only` | text | `"1"` for a message built into the firmware |

Unconfirmed: whether some firmware gives the list at the top of the answer
(`quick_resp_audio`) or entries without their `file_N` wrapper, and whether
a doorbell plays a message whose identifier is sent as a number (the Tapo
app sends it as text on a D205, with `force` `"1"`, and a D230 lists it as
text).

An unknown identifier is refused with the positive error code 72102
(`NOT_EXIST_QUICK_RESPONSE`), in the entry of the request inside the batch:
a positive code is a refusal like a negative one.

Example answer of `getQuickRespList`, in the form a D230 gives:

```json
{
  "quick_response": {
    "quick_resp_audio": [
      {"file_1": {"id": "13056", "name": "Please wait", "index": "1", "duration": "1600", "read_only": "1"}},
      {"file_2": {"id": "13057", "name": "Leave it at the door", "index": "2", "duration": "3722", "read_only": "1"}},
      {"file_3": {"id": "13058", "name": "No thanks", "index": "3", "duration": "2349", "read_only": "1"}}
    ]
  }
}
```

Implemented. `custom_components/tapo_kasa/select.py` describes the
`quick_response` select ("Quick response"), from the `QUICK_RESPONSES` read
of `custom_components/tapo_kasa/client/catalog.py`, sent at each refresh in
one of its two forms:

- the read is first sent in the `table` form,
  `{"quick_response":{"table":["quick_resp_audio"]}}`, as the Tapo app
  sends it; a doorbell that refuses that form, or answers it with nothing
  (an object holding only empty objects, at any depth, `_hollow` in
  `custom_components/tapo_kasa/client/device.py`), is sent the other form,
  `{"quick_response":{}}` (`fallback_params`), at the next refresh, and the
  read goes on alternating between the two forms while neither is
  answered; an answer with nothing in it is no answer and leaves the
  previous list in place; a new firmware or a new component list starts
  over from the `table` form;
- it exists when the doorbell lists at least one message (`_quick_responses`
  reads the section or the top of the answer, `_table_items` unwraps the
  entries, whatever the name of their wrapper); a doorbell that lists no
  message in either form gets no select (a TD20 on firmware 1.2.6 answers
  the bare form with an empty section; Unconfirmed: its answer to the
  `table` form);
- its options are the names of the messages; a message without a name is
  offered under its identifier, and names shared by several messages are
  followed by the identifier of each (`_labelled`);
- since the list comes from the doorbell, at most the first 64 messages are offered, and any label longer than 255 characters (the longest state Home Assistant keeps) is left out; a list cut either way is logged once at debug level (`_offered` in `custom_components/tapo_kasa/entity.py`);
- picking an option sends `playQuickResp` with `{"id":<id>,"force":"force"}`,
  the identifier always sent as text, as the Tapo app sends it, whatever
  JSON type the list gives it (`_quick_response_play`);
- it acts rather than sets: it shows no current option (`_no_option`) and is
  not followed by a read of the device (`refresh=False`);
- an identifier the doorbell does not have, for example the one of a
  message deleted in the Tapo app since the last read, is refused with
  72102, reported as the translated error `quick_response_unknown` ("The
  quick response no longer exists on the doorbell"); a doorbell reached
  directly is then read again at once (`stale_errors`), which brings the
  messages it has, while a doorbell paired with a hub keeps the option until
  the next refresh of the hub.

The read is offered to every lensed device and kept by the ones that
answer it: no component gates it, so a camera that answers it would get the
select too.

Not implemented: the integration has no entity that stops a message
(`stopQuickResp`), and does not read `getQuickRespCapability`.

## Chimes a doorbell rings

A doorbell can ring three kinds of chimes:

| Chime | How it is driven | Seen from the doorbell |
|---|---|---|
| A mechanical or digital chime wired to the doorbell terminals (wired doorbells) | The doorbell closes the chime circuit on a press. TP-Link states that a D225, a D235 or a TD25 rings it only on the wiring, without the jumper cable and with the "always on" mode disabled | A setting of the doorbell in the Tapo app (chime type) |
| A Tapo chime (D100C) | Paired in the Tapo app; it rings on the ring announcement, with its own tone, volume and duration per doorbell | `chimeCtrl` reads below; on the chime itself, its pair list (see [chimes.md](chimes.md)) |
| A Tapo hub that can ring: TP-Link lists the H100 (from firmware 1.5.10), the H110 (1.1.0), the H200 (1.4.0) and the H500 (1.0.5), and not the KH100 | Paired in the Tapo app. An H500 and a D100C ring for the same press of a D235. According to TP-Link, a D230 paired with an H500 rings it only once the hub is also added as a chime of the doorbell. Unconfirmed: the hub plays the ring through its siren, with a tone of its doorbell tones | Hub settings (see [hubs.md](hubs.md) and [camera-hubs.md](camera-hubs.md)) |

A D235 on firmware 1.2.2 lists an `existingChime` component (version 1),
expected to carry the chime type setting (mechanical, digital, no chime) of
a wired doorbell. Unconfirmed: its requests and values; a request of the
Tapo app captured while the setting is changed would confirm them.

### Doorbell side requests

A doorbell that lists the `chimeCtrl` component (D130, TD21, D235 and the
D225 of the test data, not the D230 behind its hub) answers the following
requests:

| Request | Parameters | Answer or effect |
|---|---|---|
| `getChimeCtrlList` | `{"chime_ctrl":{"get_paired_device_list":{}}}` | `mac_addr_list` at the top of the answer: the chimes paired with the doorbell, empty on a TD20 on firmware 1.2.6 with nothing paired. Unconfirmed: the form of an entry |
| `getChimeRingPlan` | `{"chime_ring_plan":{"name":"chn1_chime_ring_plan"}}` | `chime_ring_plan.chn1_chime_ring_plan` with an `enabled` flag and one schedule, `ring_plan_1`: the silent hours of the chime |
| `setChimeRingPlan` | `{"chime_ring_plan":{"chn1_chime_ring_plan":{"enabled":"on"\|"off","ring_plan_1":<plan>}}}` | Sets the silent hours of the chime |
| `getRingStatus` | `{"ring":{"name":"status"}}` | `ring.status.enabled` `on` or `off`; `on` on a TD20 on firmware 1.2.6, on a D260 on firmware 1.6.8 and on the D225 of the test data. A D230 behind an H200 answers it too, without the `chimeCtrl` component |
| `setRingStatus` | `{"ring":{"status":{"enabled":"on"\|"off"}}}` | Turns the ring on or off |

`ring_plan_1` has the form of the other plans of a camera,
`HHMM-HHMM,<days>` with the days as a bit mask (127 every day; see
[cameras/alarm.md](cameras/alarm.md#schedules)); a TD20 with no silent hours
answers `enabled` `off` and `0000-0000,127`. `getChimeCtrlList` answers
`mac_addr_list` at the top of the answer. Unconfirmed: the effect of
`ring.status` (muting the chimes while the doorbell still reports presses, a
"do not disturb", is expected), that `chime_ring_plan` holds the silent
hours set in the Tapo app, and the form of an entry of `mac_addr_list`. A
`getChimeRingPlan` answer with silent hours set in the Tapo app, a
`getChimeCtrlList` answer with a chime paired and a press with `ring.status`
`off` would confirm them.

Not implemented: the integration sends none of these requests. It has no
entity for the ring on or off, the chime ring plan nor the list of paired
chimes of a doorbell. The settings of a Tapo chime are reached from the
chime itself (see [chimes.md](chimes.md)).

## Doorbell night vision

Doorbells that list `doorbellNightVision` (TD21, D230), and the D225 of the
test data, report the night vision mode `dbl_night_vision` in
`image.switch.night_vision_mode` (read by `getNightVisionModeConfig`,
written by `setNightVisionModeConfig`, see
[cameras/image-and-light.md](cameras/image-and-light.md)). It is the
doorbell's own automatic night mode, next to the infrared, full color and
smart modes of a camera.

Implemented. The `night_vision_mode` select ("Night vision") of
`custom_components/tapo_kasa/select.py` maps `dbl_night_vision` to the
option `doorbell` (`TapoKasaNightVisionMode.DOORBELL`, shown as "Doorbell"),
and offers it when the device lists it among its night vision modes.

## LED

A doorbell reports its LED (the ring around the button) with the camera
request `getLedStatus` (`{"led":{"name":["config"]}}`), answered as
`led.config.enabled`. With the `led` component at version 2 (D130, TD21,
D225), the value can be `auto` besides `on` and `off`. The write is
`setLedStatus` with `{"led":{"config":{"enabled":"on"|"off"}}}`.

Implemented. The `led` switch ("LED") of
`custom_components/tapo_kasa/switch.py` reads `led.config.enabled` and is on
for any value other than `off` (`partial(ne, "off")`), so a doorbell set to
`auto` shows its LED as on. Turning it on writes `on`, so a doorbell set to
`auto` in the Tapo app leaves the automatic mode when the switch is turned
off then on from Home Assistant.

Unconfirmed: whether `setLedStatus` accepts `auto` from a local request.

## Battery doorbells

A battery doorbell (TD20, TD21, D205, D210, the D230 behind its hub, and
the hybrid models while on battery) sleeps between events to save its
battery. While it sleeps it does not answer on TCP port 443, it serves no
RTSP stream and no ONVIF, and any connection to port 443 wakes it up and
costs battery. The power members, the sleep and wake-up behaviour and the
refresh constraints are described in [cameras/power.md](cameras/power.md);
this section lists what is specific to doorbells.

A D230 behind an H200 has no address on the LAN and offers neither RTSP nor
ONVIF: its pictures go through the media service of the hub, on port 8800
(the role of the `batCamRtsp` component it lists is unknown). A D210 on
battery offers neither. Unconfirmed: whether a TD21 serves one of them while
it is awake; an RTSP and an ONVIF request sent to an awake TD21 would
confirm it.

### Wake-up trigger

A doorbell with the `wakeUp` component (TD21, D230) chooses what wakes it
up:

| Request | Parameters | Answer or effect |
|---|---|---|
| `getWakeUpConfig` | `{"wake_up":{"name":"config"}}` | `wake_up.config.wake_up_type` |
| `setWakeUpConfig` | `{"wake_up":{"config":{"wake_up_type":"doorbell"\|"detection"}}}` | `doorbell`: the doorbell wakes for a press only; `detection`: it also wakes for a detection of its passive infrared sensor, at a higher battery cost |

Not implemented: the integration neither reads nor writes the wake-up
trigger.

### Passive infrared sensor and clips

A battery doorbell detects motion with a passive infrared sensor (`pir`
component) and records clips of a set length (`clips` component):

| Request | Parameters | Answer or effect |
|---|---|---|
| `getPirSensitivity` | `{"pir":{"name":"config"}}` | `pir.config.sensitivity`, a number written as text (`"30"` on a TD20 on firmware 1.2.6) |
| `setPirSensitivity` | `{"pir":{"config":{"sensitivity":"<sensitivity>"}}}` | Sensitivity of the sensor, a number written as text |
| `getClipsConfig` | `{"clips":{"name":"config"}}` | `clips.config` with `clips_length`, `record_buffer`, `retrigger_time`, JSON numbers in seconds |
| `setClipsConfig` | `{"clips":{"config":{"clips_length":<seconds>,"record_buffer":<seconds>,"retrigger_time":<seconds>}}}` | Clip length and pre-record buffer in seconds, and the quiet time in seconds before a new clip; the three are written together |

The clip members are JSON numbers: a TD20 on firmware 1.2.6 in its
`super_power_saving` operating mode reports a 15-second clip, a 6-second
buffer and a 15-second quiet time. Unconfirmed: the method
names of the two writes (`setPirSensitivity` and `setClipsConfig` are
expected from the reads) and the ranges a write accepts (a sensitivity of
10 to 100, a clip length up to 120 seconds, a buffer of 3 to 10 seconds and
a quiet time up to 60 seconds are expected); the requests sent by the Tapo
app while these settings are changed would confirm them.

Not implemented: the integration has no entity for the PIR sensitivity nor
the clip settings. Detections of a battery doorbell are not reported as
binary sensors either: they need ONVIF, which battery devices do not serve
(see [cameras/detection.md](cameras/detection.md) and
[cameras/power.md](cameras/power.md)).

### Battery doorbells behind an H200 hub

The D230 is sold with an H200 camera hub and is reached through it (see
[camera-hubs.md](camera-hubs.md) and [hub-children.md](hub-children.md)):

- the hub lists it in its child list with `category` `camera`, a
  `device_type` that depends on the D230 (see
  [Telling a doorbell from a camera](#telling-a-doorbell-from-a-camera)), its
  `online` state, its MAC address (with colons) and its battery members
  (`battery_percent`, `battery_charging`, `low_battery`,
  `battery_temperature`, `battery_voltage`, see
  [cameras/power.md](cameras/power.md));
- every request to the doorbell is wrapped by the hub in `controlChild`
  with `{"childControl":{"device_id":<child id>,"request_data":<request>}}`;
- the doorbell answers `getDeviceInfo` with its `basic_info`, including
  `power`, `battery_percent` and `power_save_mode`;
- its recordings are stored on the hub, and its own `getSdCardStatus`
  reports its card as offline;
- its ring announcements come from the address of the hub;
- its alarm settings are the flat ones of battery devices
  (`getAlarmConfig` with `{"msg_alarm":{}}`, where `alarm_mode` holds
  `siren` rather than `sound`, see [cameras/alarm.md](cameras/alarm.md)).

Implemented. The integration creates a device for each doorbell child of
an H200 or H500 (category `camera` or `ipcamera`), with its own coordinator
that follows the `online` state the hub reports; the children are added and
removed while the entry runs, without a reload (see
[camera-hubs.md](camera-hubs.md#one-entry-for-the-hub-and-its-children)). A write to a child the hub reports offline is refused locally
(`TapoKasaChildOfflineError`), without waking anything. The press of a
child doorbell is reported as described in
[How the integration reports a press](#how-the-integration-reports-a-press).

A doorbell an H500 attaches, such as a TD21, is not in its child list: the
hub lists it apart, with `getGeneralDeviceList`, and it keeps its own
address on the LAN (Unconfirmed: H500 on firmware 1.3.20). The entry of the
hub gives its device three settings as binary sensors and no ring, still or
control, since the hub relays nothing to it. A config entry of its own,
reached directly, adds everything else to the same device: that entry reads
the doorbell and fires its rings, while the entities that only the hub can
provide stay (see
[camera-hubs.md](camera-hubs.md#cameras-listed-apart-getgeneraldevicelist)
and [camera-hubs.md](camera-hubs.md#one-device-per-product)). The entry of
the hub looks for such a doorbell on the network and offers it as a
discovered device, its host already filled in (see
[camera-hubs.md](camera-hubs.md#cameras-found-on-the-network)).

### Hybrid doorbells

The D225, the D235, the D260 and the TD25 run either on their battery or on
the doorbell wiring. On the wiring they can be kept awake (the "always on"
mode): a D235 then serves RTSP (from firmware 1.1.14 on). TP-Link states
that the D225, the D235 and the TD25 serve RTSP only that way, with the
jumper cable installed on the wired chime. On battery, or on the wiring
without the "always on" mode, they behave like battery doorbells.

A D225 on firmware 1.2.2 (Build 260210) serves ONVIF: it takes pull points
on TCP ports 2020, 1024 and 1025, and its `GetEventProperties` lists
detections (motion, intrusion, line crossing, person, and the smart events
that carry vehicles, pets and packages) but nothing for its button. The mode
it ran in is not known. Unconfirmed: whether a D235, a D260 or a TD25 kept
awake serves ONVIF. TP-Link states that the D235 supports it (profile S),
without an event for its button, but a D235 on firmware 1.2.3 was found
without it, its mode not known; an ONVIF request to a doorbell kept awake
would confirm it.

Before firmware 1.1.16 (Build 250118), a D225, a D235 or a TD25 kept awake
stopped sending its presses to the phone while an RTSP or ONVIF client was
connected, as Home Assistant is for the live video and the detections:
TP-Link states that this firmware fixes it. The chime does not depend on the
phone: it went on ringing for a D235 on firmware 1.1.16 whose presses no longer
reached the phone at all.

The power source is reported in `basic_info.power` or
`basic_info.power_mode`: `BATTERY` or `SOLAR` on battery, `W-ALWAYS-ON` for
a D235 on firmware 1.2.2 kept awake on the wiring; `getPowerMode`
(`{"battery":{"name":"power"}}`) answers `battery.power.mode` (`battery` on
a TD20). Unconfirmed: whether a D260 reports `wired_always_on` there or in
`basic_info`.

A D235 on firmware 1.2.2 kept awake on the wiring still reports
`battery_percent`, `battery_charging` (`NO`), `low_battery` and the
`battery` component, next to `power_mode` `W-ALWAYS-ON` and
`power_save_mode` `off`: only `power_mode` tells that it is kept awake.
Unconfirmed: the members of a D260 in that mode. Recordings of a D235 carry
Opus audio at 48 kHz (MPEG-TS stream type 0x06, see
[../protocols/media.md](../protocols/media.md)).

Implemented. The integration classes a device as battery powered when it
lists the `battery` component, reports `battery_percent`, or reports
`power` `BATTERY`, unless its `power` or `power_mode` member contains
`ALWAYS` in any case (`W-ALWAYS-ON`, `wired_always_on`; `_battery_powered`
in `custom_components/tapo_kasa/client/device.py`). A hybrid doorbell kept
awake on the wiring is therefore handled as a mains powered doorbell: RTSP
streams, ONVIF detections when the entry holds a camera account, its clock
set from Home Assistant, and a refresh every 30 seconds, while it keeps its
battery sensors. When the mode changes while the entry runs, the entry is
reloaded once, so that the stream, the events and the interval follow (see
[cameras/power.md](cameras/power.md#classification)). On battery, or wired
without the "always on" mode, it is handled as a battery doorbell. A
device that reports only `SOLAR`, without `battery_percent` or the
`battery` component, is handled as mains powered.

## What the integration exposes for a doorbell

A doorbell gets the entities of a camera, kept when the doorbell answers
the matching read (see [cameras/README.md](cameras/README.md) and the
documents next to it), plus the doorbell entities. The table sums up what
matters for a doorbell, with the status of each feature in the integration.

| Feature | Platform and key | Mains powered doorbell | Battery doorbell or hub child | Status |
|---|---|---|---|---|
| Press of the button | `event` `doorbell` | Yes | Yes | Implemented |
| Quick responses | `select` `quick_response` | When listed in the answer to the `table` form or to `{"quick_response":{}}` | When listed in the answer to the `table` form or to `{"quick_response":{}}` | Implemented |
| Stop of a quick response (`stopQuickResp`) | – | – | – | Not implemented |
| Presses kept in the recording index (`searchDetectionList`) | – | – | – | Not implemented |
| Time of the last alarm (press or detection) | `sensor` `last_alert` | At each refresh (30 seconds) | At each refresh (10 minutes) | Implemented |
| Live video | `camera` `camera` (main entity, high definition stream), `sd_stream` | With a camera account in the entry, a hybrid doorbell kept awake on its wiring included | No stream | Implemented |
| Still images | `camera` `camera` (stills) | Fallback of the stream entity | Stills only, at most one per refresh interval | Implemented |
| Talk-back speaker (any audio Home Assistant can play) | `media_player` `speaker` | When the volume is reported | When the volume is reported; each playback wakes the device | Implemented |
| Speaker and microphone volume, microphone on or off, noise cancellation | `number` `speaker_volume`, `microphone_volume`; `switch` `microphone`, `noise_cancellation` (see [cameras/README.md](cameras/README.md)) | When reported | When reported | Implemented |
| Detections (motion, person, vehicle, pet, package…) | `binary_sensor` | Through ONVIF, with a camera account | None (no ONVIF) | Implemented for mains powered doorbells; Not implemented for battery doorbells |
| Detection settings | `switch`, `select`, `number` (see [cameras/detection.md](cameras/detection.md)) | When reported | When reported | Implemented |
| Alarm (siren and light) | `siren`, `select`, `number` (see [cameras/alarm.md](cameras/alarm.md)) | Section `msg_alarm.chn1_msg_alarm_info` | Flat `msg_alarm` settings | Implemented |
| Night vision with the doorbell mode | `select` `night_vision_mode`, option `doorbell` | When listed | When listed | Implemented |
| LED, with `auto` shown as on | `switch` `led` | Yes | Yes | Implemented |
| Privacy mode | `switch` `privacy_mode` and the camera entity (see [cameras/system.md](cameras/system.md)) | Yes | Yes | Implemented |
| Battery level | `sensor` `battery` | – | Yes | Implemented |
| Charging, low battery, power source, power saving | – | – | – | Not implemented (see [cameras/power.md](cameras/power.md)) |
| Ring on or off (`ring.status`) | – | – | – | Not implemented |
| Chime ring plan and paired chimes of the doorbell | – | – | – | Not implemented |
| Chime type of a wired doorbell | – | – | – | Not implemented (request unknown) |
| Wake-up trigger, PIR sensitivity, clip settings | – | – | – | Not implemented |
| Clock set from Home Assistant | `button` `sync_clock` and the `time_sync` option, through ONVIF | With a camera account | No (no ONVIF) | Implemented for mains powered doorbells only |
| Firmware | `update` `firmware` (see [cameras/system.md](cameras/system.md)) | Yes | Yes, refused on a low battery | Implemented |

The firmware update of a battery doorbell is refused by the device when
its battery is too low: the device answers error code -90404, which the
integration reports with the translated error "The battery is too low to
update the firmware" (`update_low_battery`, `_CODE_LOW_ENERGY` in
`custom_components/tapo_kasa/update.py`).

## Quirks

- A doorbell with no Tapo chime nor hub to ring sends no ring announcement,
  and one heard so far can stop (a D205 on firmware 1.2.8); pairing a chime
  or a hub that can ring makes it announce its presses.
- A D230 is announced from the address of its H200, and the announcement
  does not tell which doorbell rang. A doorbell on the Wi-Fi announces
  itself from its own address, whatever hub it rings.
- A chime that rings does not prove that the press was announced on the
  network of Home Assistant: it can get its signal from the vendor cloud.
- The ring announcement is a limited broadcast: it does not leave the
  network segment and VLAN of the doorbell or hub.
- A D210 on battery does not update its last alarm, and a D130 did not
  within seconds of a press: neither the time nor the type of a press can be
  read back from them.
- `last_alarm_time` is reported as a string on some firmware and as a
  number on others, and as `"0"` or an empty string when there is no alarm.
- The LED of a doorbell can be `auto`, a third value next to `on` and
  `off`.
- Some doorbells answer `getQuickRespList` with `{"quick_response":{}}`
  with their list, others with an empty section, the list then coming with
  the `table` form; the entries of the list are wrapped in `file_N`
  objects, and their identifier is a text on some firmware and a number on
  others.
- Battery doorbells serve no RTSP stream and no ONVIF while asleep, and
  every request, still or playback wakes them up.
- A hybrid doorbell kept "always on" on the wiring streams like a mains
  powered doorbell, but still reports its battery members and component (a
  D235 on firmware 1.2.2): only `power_mode` `W-ALWAYS-ON` tells the mode.
- An H200 lists a D230 of hardware 1.0 with the family of the cameras: only
  its model and its commercial name tell that it is a doorbell.

## Unconfirmed points

- Whether the hardware or the firmware of a D230 decides the family its hub
  gives it, and the family a D230 of hardware 1.0 gives itself.
- The `last_alarm_type` value of a press (`ring` and `doorbell` are the
  values the integration accepts), and whether the last alarm of a D130
  tells a press later than a few seconds after it.
- Why a D205 on 1.2.3 and a D225 on 1.2.2 sent no ring announcement.
- Whether a wired mechanical or digital chime makes the doorbell send the
  ring announcement.
- Whether an H500 announces the rings of a D230 from its own address, and
  whether an H200 also announces those of a doorbell on the Wi-Fi.
- Whether a D130, a D210 and a D225 announce a press with nothing paired.
- Whether a doorbell announces a press while it sleeps, has no Internet
  access or refuses its login (expected), and how long after the press;
  whether an H200 does for a D230 while it has no Internet access or does
  not answer the requests of the integration.
- Whether the silent hours of a chime hold the announcement back, and
  whether anything else than a press, such as a call answered, sends a
  datagram to the same port.
- Whether the announcement of a doorbell connected to the Wi-Fi of its hub
  reaches the rest of the network.
- The requests and values of the chime type setting (`existingChime`
  component) of a wired doorbell.
- The effect of `ring.status`, the content of the chime ring plan, and the
  form of an entry of `mac_addr_list`.
- Whether some firmware gives the quick response list at the top of the
  answer or without `file_N` wrappers, and whether a doorbell plays a
  quick response whose identifier is sent as a number.
- Whether `setLedStatus` accepts `auto`.
- The method names of the PIR sensitivity and clip writes, and the ranges
  they accept.
- The `basic_info` members of a D260 running wired and always on, and
  whether a D235, a D260 or a TD25 then serves ONVIF.
- Whether a TD21 serves RTSP or ONVIF while awake, and the role of
  `batCamRtsp`.
- The DHCP host name of the TD series.
