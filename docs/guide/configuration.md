# Configuration

This page describes what a device needs before it is added, how it is
found and added, the options of an entry, and how devices are
reauthenticated, reconfigured, paired, unpaired, moved between a hub and an
entry of their own, deleted and removed afterwards. No YAML configuration is
required: everything is set up from the interface.

Each device you add gets a line of its own, its *entry* (*config entry* in
the messages of Home Assistant), under **Settings → Devices & services →
Tapo / Kasa**, where Home Assistant lists all of them, cameras included,
under **Hubs**. Its **⋮** menu holds **Reload**, **Reconfigure**, **Disable**
and **Delete**.

## Requirements in detail

- Home Assistant 2026.11.0 or later.
- The device on the same local network as Home Assistant, reachable on the
  ports listed under [Network ports](#network-ports).
- For cameras, doorbells and hubs: **Third-party compatibility** enabled in
  the Tapo app, under **Me → Third-Party Services → Third-Party
  Compatibility** (**Me → Tapo Lab** on older app versions). Firmware
  released from late 2025 onwards refuses the logins of any application
  other than the Tapo apps until it is on. The setting belongs to the
  TP-Link account and is pushed to every device of the account, but it can
  stay unapplied on one of them: turn it on, or off and on again, while the
  device is online.
- The password of the TP-Link account the device is registered to; for a chime
  or a smart hub without cameras (H100, H110, KH100), its e-mail address too.
- Optional, for the video streams, the detections and the clock
  synchronisation of a camera or doorbell on mains power: a **camera
  account**, created in the Tapo app in the settings of the device under
  **Advanced settings → Camera account**. It is separate from the TP-Link
  account. A battery powered camera or doorbell takes none.
- FFmpeg, for the speaker and the recordings: included in Home Assistant OS
  and in the container image, and to be installed on the host of an
  installation in a Python virtual environment.

Details: [third-party compatibility](../devices/cameras/system.md#third-party-compatibility),
[accounts of a camera](../devices/cameras/system.md#accounts-of-a-camera),
[the account a camera expects](../protocols/camera-channel.md#account-the-device-expects),
[the camera account of the video streams](../protocols/media.md#account).

## Network ports

Ports used on the local network (never open them to the internet):

| Port | Direction | Used for | Devices |
|---|---|---|---|
| UDP 20002, 20004 | Home Assistant → device | Identification of the device, without credentials | All |
| UDP 20002, 20004 | Home Assistant → network (broadcast), or each address next to the hub when the hub is on another network | Search of the cameras a hub lists, without credentials (see [Cameras a hub lists](#cameras-a-hub-lists)) | Camera hubs |
| TCP 443 | Home Assistant → device | Control (HTTPS) | Cameras, doorbells, camera hubs |
| TCP 80 or 4433 | Home Assistant → device | Control | Chimes, smart hubs |
| TCP 8800 | Home Assistant → device | Stills, recordings, speaker | Cameras, doorbells, camera hubs |
| TCP 554 | Home Assistant → device | Video streams (RTSP), with the camera account | Cameras and doorbells on mains power |
| TCP 2020 | Home Assistant → device | Detections and clock (ONVIF), with the camera account | Cameras and doorbells on mains power |
| UDP 20005 | device → Home Assistant | Doorbell rings | Doorbells, hubs with doorbells |
| TCP, a free port chosen at each start | Home Assistant → itself | Live video, handed to the players of Home Assistant (see [Local address of the live video](security-and-privacy.md#local-address-of-the-live-video)) | Cameras and doorbells on mains power, with the camera account |

The last port only listens inside the machine that runs Home Assistant: there
is nothing to open for it in a firewall.

The sensors, buttons, switches and valves paired with a hub, and the battery
cameras and doorbells an H200 relays, need nothing more: Home Assistant only
talks to their hub. A camera on your Wi-Fi, such as those of an H500, needs
the ports of a camera once it is added on its own.

Details: [transports and ports](../devices/README.md#transports-and-ports),
[identification on ports 20002 and 20004](../protocols/discovery.md#udp-discovery-on-ports-20002-and-20004),
[the media session on port 8800](../protocols/media.md#media-session-on-tcp-8800),
[RTSP](../protocols/media.md#rtsp),
[ONVIF events](../protocols/events.md#onvif-events),
[doorbell rings](../protocols/events.md#doorbell-rings).

## Adding a device

Add each device from **Settings → Devices & services → Add integration →
Tapo / Kasa**. To add several devices, add the integration once per device;
the devices paired with a hub come with the entry of the hub (see
[Devices paired with a hub](#devices-paired-with-a-hub)).

While devices wait under *Discovered*, **Add integration → Tapo / Kasa** lists
them first: select **Set up another instance of Tapo / Kasa**, the last line,
to enter an address.

Step overview:

1. **Add a TP-Link device**
   - **Host**: IP address or hostname of the device on your network. To find
     the IP address, open the device in the Tapo app, then the gear icon at
     the top right, then **Device Info**; your router lists it too.
   - **Port**: leave empty to let the integration find it. Only needed for
     a device reached through a forwarded port.
   - The device is then identified, without any credential, while a progress
     screen is shown: the integration learns how it logs in and, on the local
     network, its MAC address, which identifies the entry. The setup stops
     when the device already has an entry, which then takes the address you
     entered. A camera or doorbell that a hub lists can be added: it stays one
     device (see
     [A camera added on its own and through its hub](#a-camera-added-on-its-own-and-through-its-hub)).
2. **TP-Link account**, for a camera, a doorbell or a camera hub (H200,
   H500)
   - **Password**: password of the TP-Link account the device is registered
     to, the one you sign in to the Tapo app with. The device checks it
     itself and accepts no other account to be controlled, which is why it
     comes first: with it, the integration identifies the device, learns
     what it offers and drives everything but the live video and the
     detections. Only the password is asked for; it is only sent to the
     device, never to the cloud.
3. **TP-Link account**, for a chime or a smart hub without cameras (H100,
   H110, KH100)
   - **Email**: e-mail address of the TP-Link account, written exactly as
     in the Tapo app.
   - **Password**: password of the TP-Link account.
4. **Camera account**, for a camera or a doorbell on mains power only
   - **Username** and **Password** of the camera account created in the
     Tapo app, under **Advanced settings → Camera account** in the settings
     of the device. It is a separate account of the camera itself, not the
     TP-Link account, and serves only the live video streams and the
     detections. They are checked by opening the standard definition stream
     of the device.
   - Leave both fields empty to set the device up without streams and
     detections; the account can be added later (see
     [Reauthentication and reconfiguration](#reauthentication-and-reconfiguration)).

Each submitted form logs in to the device exactly once: devices suspend
logins for a while after a few refused attempts, about 30 minutes on the
cameras (see [Credentials and logins](troubleshooting.md#credentials-and-logins)).
Check the password before submitting the form. Errors are shown on the form
so the input can be corrected.

Details: [identification of a device](../protocols/discovery.md#how-the-integration-does-it),
[the config flow](../integration/architecture.md#config-flow),
[the lockout of the logins](../protocols/camera-channel.md#lockout).

## Moving a device from another integration

This integration has its own domain, `tapo_kasa`: the entries, entities and
automations of another integration that drove the same device are not
migrated. Remove the entry of a device from the other integration before
adding the device here: a device accepts only a few sessions at a time.
Another program that listens for the doorbell rings on UDP port 20005 and
shares the port, as Home Assistant does, receives every ring too; one that
holds the port alone keeps the rings from Home Assistant, which then only
looks for them when the doorbells are read, and misses most of them (see
[Doorbell rings](troubleshooting.md#doorbell-rings)).

The same holds for a hub already set up in another integration: remove it
there before adding it here (see
[Sharing a device with another integration](limitations.md#sharing-a-device-with-another-integration)).
What this integration does not offer is listed under
[Features not offered](limitations.md#features-not-offered).

Details: [concurrency and connection reuse](../protocols/camera-channel.md#concurrency-and-connection-reuse),
[how the integration receives the rings](../protocols/events.md#how-the-integration-receives-rings).

## Automatic discovery

Home Assistant finds the devices of your network in two ways: from what they
announce to the network when they join it (DHCP discovery), and from the
search the entry of a camera hub makes (see
[Cameras a hub lists](#cameras-a-hub-lists)). A device without an entry found
either way is identified, without any credential, then shown under
*Discovered* in **Settings → Devices & services**, where it can be set up or
ignored.

- DHCP discovery recognises the host names the devices announce, which start
  with their model: followed by the end of their MAC address for the cameras
  (C…, TC…), the doorbells and chimes (D…, TD…) and the camera hubs (H200,
  H500). The smart hubs announce their model alone or followed by more text,
  as devices of other makers do, so their host name only counts together with
  a TP-Link range of MAC addresses of their line: `3C:52:A1`, `9C:A2:F4` and
  `18:69:45` for the Tapo hubs (H100, H110), and `F0:A7:31`, `A8:42:A1` and
  `0C:EF:15` for the Kasa hub (KH100).
- No range of MAC addresses is used on its own, since the devices share
  their ranges with other TP-Link products: a device that announces another
  host name, or a smart hub in another range, is not discovered that way,
  and is added by its address.
- The confirmation of a discovered device shows its IP address, and the name
  of the hub when a hub set up here lists the device (see
  [A camera added on its own and through its hub](#a-camera-added-on-its-own-and-through-its-hub)).
  The setup then continues with the account the device logs in with, as
  under [Adding a device](#adding-a-device). In rare cases the hub is only
  recognised after you entered your password: one more confirmation then
  names it. Confirm it to go on.
- **Check the device first**: this extra step comes after the confirmation for
  a device that logs in the way older devices and firmware do: it is sent your
  password, in a form that can be used again, before it has proved that it is
  your device. Compare the IP address shown with the one the Tapo app gives for the
  device (see **Host** under [Adding a device](#adding-a-device)), and update
  its firmware there if an update is offered. If the address is not the one of
  your device, close the window, leave that offer aside, and add the device by
  the IP address the Tapo app shows, with **Add integration → Tapo / Kasa →
  Set up another instance of Tapo / Kasa** (see
  [Adding a device](#adding-a-device)). A device you add by its address has no
  such step (see
  [Discovered devices](security-and-privacy.md#discovered-devices)).

A device you have added needs no reconfiguration when its address changes:

- When a configured device, hubs included, announces a new IP address through
  DHCP, its entry takes that address and is reloaded. The device is
  recognised by its MAC address, whatever host name it announces.
- The search of a hub gives the new address of a camera only to an entry that
  fails to be set up and was added with an IP address. An entry that is set
  up keeps its address, and one added with a host name keeps that name.

A device that still waits under *Discovered* keeps the address it was found
at. If it has taken another one meanwhile, the setup tells that the device
cannot be reached: add it by its current address (see
[Adding a device](#adding-a-device)), which closes the offer.

Details: [DHCP host names](../protocols/discovery.md#dhcp-host-names),
[how a discovered device is handled](../protocols/discovery.md#entry-points),
[discovery of a device a hub lists](../devices/camera-hubs.md#one-device-per-product).

## Cameras a hub lists

A camera hub lists two kinds of cameras and doorbells:

- **Battery cameras an H200 relays by radio** (its *child list*). They talk to
  the hub, not to your network, and the hub gives Home Assistant everything it
  relays for them: stills, settings, lamps, alarm, recordings. Nothing more
  needs to be added.
- **Cameras on your Wi-Fi** (listed *apart* from the child list): all those of
  an H500, and those that keep their recordings on an H200 from firmware 1.6.
  The hub relays nothing for them, and only gives their *three diagnostic
  sensors*: *Recording to hub storage*, *Continuous recording* and *Backup
  Wi-Fi*, disabled by default (see
  [Binary sensors](entities.md#binary-sensors)). Until such a camera is added
  on its own, its device therefore looks empty.

Everything else a camera on your Wi-Fi offers, live video and detections
included, needs an entry of its own. The entry of the hub therefore searches
the network for those that have none, and offers each one it finds under
*Discovered* in **Settings → Devices & services**, under the name it has in
Home Assistant, with a confirmation that names the hub.

Two things are done in the Tapo app. The setup tells when it needs each of
them, and you can also prepare them first:

1. Turn on **Third-Party Compatibility** under **Me → Third-Party Services →
   Third-Party Compatibility** (**Me → Tapo Lab** on older app versions),
   while the camera is online. This is done once for all your devices.
2. In the settings of **each** camera or doorbell on mains power, create its
   **camera account**, under **Advanced settings → Camera account**: the live
   video and the detections use it. Each camera has its own; you may choose
   the same username and password for all of them. A battery powered camera or
   doorbell has none.

Then set the camera up in Home Assistant:

1. Under *Discovered*, select **Add** on the offer, then confirm it.
2. If **Check the device first** shows (see
   [Automatic discovery](#automatic-discovery)), compare the IP address with
   the one the Tapo app gives for the camera. If they differ, close the window,
   leave that offer aside, and add the camera by the IP address the Tapo app
   shows, with **Add integration → Tapo / Kasa → Set up another instance of
   Tapo / Kasa** (see [Adding a device](#adding-a-device)).
3. Enter the password of your TP-Link account, then, for a camera on mains
   power, its camera account.

The camera stays the device it was, with its area, its name and the three
diagnostic sensors of the hub, and gains everything it offers directly. What
each step asks is under [Adding a device](#adding-a-device).

**When the hub searches.** At the setup of its entry, and at once when a
camera starts to need it: the hub lists a new one, the entry of one is deleted
or fails to be set up, or an ignored offer is taken back. The search is then
repeated every 15 minutes until each of these cameras was offered or its entry
works again. A battery camera that sleeps can only answer every second search,
so it is offered about 15 minutes later at the soonest; wait half an hour
before looking for another cause (see
[Known limitations](limitations.md#hubs-and-paired-devices)).

**Where it searches.** On the networks Home Assistant is on, with one
broadcast each. These are the networks of the adapters enabled under
**Settings → System → Network**: if Home Assistant has several, clear
**Autoconfigure** there, select the adapter of your cameras as well as the
one already in use, then restart Home Assistant, as that page asks.

When the hub is on another network, such as a separate VLAN, or when Home
Assistant runs in a container with a network of its own, the addresses next
to the one of the hub (those that share its first three numbers) are also
asked one by one, 20 per second at most. These addresses are asked when the
entry of the hub is set up, then every 6 hours. When another camera starts to
need it, they are asked again sooner, but never within 15 minutes of the
previous time. A battery camera that sleeps on such a network can therefore
take 6 hours to be offered. This is not done for a hub added with a host name
rather than an IP address.

**What else it offers.** Any other camera, doorbell, chime or hub without an
entry that answers the same search is offered like a device found by DHCP
discovery, up to 32 of them until the entry of the hub is reloaded.

**What it does not offer:**

- a battery camera or doorbell the hub relays: it is not on your network, and
  the hub already gives everything it offers that way;
- a camera whose own entry is disabled: enable that entry instead;
- a camera whose offer you ignored: in **Settings → Devices & services**,
  open the menu at the top right, select **Show ignored integrations**, then
  **Stop ignoring** on the camera; the hub searches for it at once;
- a camera whose offer ended without an entry since the entry of the hub was
  set up, as when the camera did not answer the identification: reload the
  entry of the hub (**⋮ → Reload**) to have it searched for again.

**Adding one by its address.** A camera that is not found is added like any
other device, with **Add integration → Tapo / Kasa** and its IP address (see
[Adding a device](#adding-a-device)); the result is the same. This is mostly
needed when the camera is on neither the network of Home Assistant nor the
one of its hub.
When Home Assistant runs in a container without host networking, the cameras
next to the hub are found, but DHCP discovery does not work. What else can
keep a camera from being offered is listed under
[A camera the hub lists is not offered](troubleshooting.md#a-camera-the-hub-lists-is-not-offered).

Details: [cameras listed apart](../devices/camera-hubs.md#cameras-listed-apart-getgeneraldevicelist),
[identification on ports 20002 and 20004](../protocols/discovery.md#udp-discovery-on-ports-20002-and-20004),
[the search in the integration](../integration/architecture.md#camera-search).

## Options

One option (**Settings → Devices & services → Tapo / Kasa → ⚙ Configure**) is
offered to the entries of cameras and doorbells and to the entries of smart
hubs (H100, H110, KH100):

- **Synchronize the clock** (off by default): keeps the clock of the device
  on the time of Home Assistant, for a device that is kept off the internet
  and cannot reach a time server. Leave it off for a device that reaches the
  internet, which takes the time by itself.
  The clock is checked when the entry is set up, then every hour, and set when
  it is more than 5 seconds off. It is also checked as soon as the device
  answers again after it was out of reach, since it may have lost its clock
  with its power. After a cut of a few seconds, which Home Assistant may not
  notice, it is checked within the hour. When the device does not take the
  time, Home Assistant tries again after 1 minute, then less and less often,
  up to every hour.
  A camera or doorbell takes the time through ONVIF, which is why it needs
  the camera account, and keeps its time zone. Some cameras stop applying
  summer time once their clock is set, until they restart (see
  [Sirens, clock and speaker](troubleshooting.md#sirens-clock-and-speaker)).
  A smart hub takes the time directly, with the offset from UTC and the time
  zone it last reported.

The entry is reloaded when the option changes. A camera or doorbell needs its
camera account for it: without it, **Configure** only tells so.
The account is added with **Reconfigure**, except on a battery powered
camera or doorbell, which takes none. An entry whose camera account is
removed loses its option. The entries of chimes and camera hubs have no
options. A *Synchronize clock* button sets the clock once, even when it is
right, whatever the option says (see [Buttons](entities.md#buttons)).

Details: [setting the clock of a camera](../devices/cameras/system.md#setting-the-clock),
[the clock of a smart hub](../devices/cameras/system.md#chime-and-hubs),
[clock synchronisation](../integration/architecture.md#clock-synchronisation).

## Reauthentication and reconfiguration

- **Reauthenticate**: offered automatically when the device refuses the stored
  password of your TP-Link account. Enter the current one (and the e-mail
  address of the account for a chime or a smart hub without cameras), not the
  password of the camera account, which is changed with **Reconfigure**. For a
  camera, a doorbell or a hub, also check that **Third-party compatibility** is
  still enabled in the Tapo app.
- **Reconfigure** (**⋮ → Reconfigure** on the entry): choose what to change.
  - **Address of the device**: a new host and port. The device found there
    must be the device of this entry: it is identified again, and one that
    announces another MAC address is refused before your password is sent to
    it. It is then logged in to with the stored credentials.
  - **Camera account**: change, add or remove the camera account. The
    password is never shown again and must be entered each time; both
    fields left empty remove the account, and the device then has no
    streams and no detections. This choice is offered for cameras and
    doorbells on mains power only. When the entry has no camera account yet,
    it only shows while Home Assistant reaches the camera: otherwise
    **Reconfigure** opens the address form directly.

A device that changes its address on the local network needs no
reconfiguration: its entry follows it (see
[Automatic discovery](#automatic-discovery)).

Details: [the config flow](../integration/architecture.md#config-flow),
[when stored parameters go stale](../protocols/discovery.md#when-stored-parameters-go-stale).

## Devices paired with a hub

A device paired with a hub comes with the entry of its hub: a sensor,
button, switch or valve is only reached through it. A device paired with
the hub after the setup gets its entities at the next read of the hub, and
a camera paired with a hub that sleeps through the setup gets its entities
when it wakes up. Each one is a device of its own in Home Assistant, linked
to the hub.

The hub relays everything for its sensors, buttons, switches and valves, and
for the battery cameras and doorbells of an H200. For the cameras on your
Wi-Fi, such as all those of an H500, it only gives the three diagnostic
sensors: [Cameras a hub lists](#cameras-a-hub-lists) tells the two kinds
apart. A camera or doorbell that is on your network can be added on its own as
well, from its discovery or by its address, and stays one device.

Details: [the child list of a smart hub](../devices/hubs.md#child-list),
[the devices paired with a camera hub](../devices/camera-hubs.md#paired-devices),
[cameras listed apart](../devices/camera-hubs.md#cameras-listed-apart-getgeneraldevicelist).

## A camera added on its own and through its hub

Home Assistant shows one device per product. A camera or doorbell that a hub
lists and that you also add on its own stays the same device, linked to the
hub, and shows the most each way offers. What that is depends on the kind of
camera (see [Cameras a hub lists](#cameras-a-hub-lists)):

| Camera | Without an entry of its own | With an entry of its own |
|---|---|---|
| On your Wi-Fi: every camera of an H500, and those that keep their recordings on an H200 | The three diagnostic sensors of the hub | Everything it offers directly, as listed under [Supported devices](devices.md#devices-reached-directly), and the three diagnostic sensors, which the hub keeps feeding |
| Battery camera an H200 relays | What the hub relays for it | Everything it offers directly; the hub sends it nothing. Recordings kept on the hub are not shown meanwhile |

With an H500, a camera has everything it offers directly while its own entry
is set up, and only the three diagnostic sensors once that entry is disabled
or deleted. Its device, its name and its area stay. The recordings the hub
keeps of it are not shown in either case (see
[Recordings](entities.md#recordings)).

Whatever you do with it, the device keeps its area, its name, its labels and
its ID, so the automations that name it go on working:

| What you do | A camera on your Wi-Fi | A battery camera an H200 relays |
|---|---|---|
| Add the camera on its own | It gains everything it offers directly, and keeps the three diagnostic sensors | It gains what only its own entry provides, and loses what only the hub provided. The entities both provide keep their entity IDs, settings and history |
| Disable its own entry | It goes back to the hub, with the three diagnostic sensors alone. Its other entities stay, disabled, and come back when you enable the entry | It goes back to the hub. The entities both provide go on; those only the entry provides stay, disabled, and come back when you enable the entry |
| Delete its own entry | It goes back to the hub, with the three diagnostic sensors alone. Its other entities are removed | It goes back to the hub, with nothing to set up again. The entities both provide go on; those only the entry provided are removed, some of them later (see below) |
| Disable the entry of the hub | With its own entry, it goes on, and the three diagnostic sensors are disabled until you enable the hub. Without one, it is disabled with the hub, unless another hub that lists it takes it over | With its own entry, it goes on as it was, provided that entry reaches it (see below). Without one, it is disabled with the hub, unless another hub that lists it takes it over |
| Delete the entry of the hub | With its own entry, it goes on, without the three diagnostic sensors and linked to no hub. Without one, it is removed with the hub, unless another hub set up here lists it: that one takes it at once | With its own entry, it goes on, linked to no hub. Without one, it is removed with the hub, unless another hub set up here lists it: that one takes it at once |
| Remove the camera from the hub in the Tapo app | With its own entry, it goes on, without the three diagnostic sensors and linked to no hub, after about a minute and a half. Without one, its device stays without entities, until you delete it, add it on its own or pair it with a hub again | The same: it goes on with its own entry, and stays without entities if it has none |
| Pair the camera with the hub again, or with another one | It is linked to that hub, and the three diagnostic sensors come back with their entity IDs and settings | It is linked to that hub. Without an entry of its own, its entities come back with their entity IDs and settings |

Good to know:

- **How long it takes.** The hub lets a camera go after about a minute and a
  half, or 15 seconds when a sensor, button, switch or valve is paired with
  it: once 3 complete lists in a row miss the camera. At each of the changes
  above, the entities can be unavailable for a moment, and those both provide
  for up to a minute when the hub takes the camera.
- After you delete the own entry of a battery camera an H200 relays, the
  entities the hub may still provide stay on the device, unavailable, until
  the camera has refused their reads several times, which can take about an
  hour and a half. They are then removed.
- When the entry of the camera is deleted while its hub is not running, all
  the entities of that entry are removed. Those the hub provides as well come
  back with their entity IDs once the hub reads the camera, but a helper that
  followed one of them, such as a switch shown as a light, has deleted itself.
- **When its own entry has the camera.** The entry of the camera takes the
  device once it has connected to the camera, and keeps it from then on, even
  while the camera is off. Until it has connected a first time, the camera
  stays with the hub, with what the hub gives.
- A battery camera an H200 relays that its own entry cannot reach, as when it
  was paired with the hub again and left your Wi-Fi network, is shown through
  the hub meanwhile, with everything the hub relays for it. Its own entry then
  tells *… relays this device through its own radio link, so it cannot be
  reached on the network …*, tries again by itself, and takes the device back
  once it reaches it.
- A camera the hub shows although it has an entry of its own, as in the two
  cases above, is disabled with the entry of the hub. It comes back when you
  enable the hub, or when its own entry reaches it.
- When two hubs list the same camera, the first one that showed it keeps it.
  The other takes it over, without any change to the device, once the first
  one stops listing it, or once the entry of the first one is disabled,
  deleted or fails to be set up. When the entry of the first one is deleted,
  the other takes the camera at once, with its area, name, labels and entity
  IDs, and the helpers that follow its entities. This holds for the entities
  the other hub provides as well: when it only gives the three diagnostic
  sensors of the camera, the others are removed, with the helpers that follow
  them. When the other one is not connected at that moment, the camera leaves
  with the deleted entry and comes back once that hub answers, with its area,
  name, labels and entity IDs, but without those helpers.
- A camera paired again can wait a minute or two before it shows again, when
  the hub still lists it under its earlier identifier (see
  [Hubs and paired devices](limitations.md#hubs-and-paired-devices)). The log
  then tells *Showing … again once … drops its earlier listing*, a message
  written only while [debug logging](troubleshooting.md#debug-logs) is on.

Details: [one device per product](../devices/camera-hubs.md#one-device-per-product),
[device registry of a camera hub](../devices/camera-hubs.md#device-registry).

## Pairing and unpairing

- **Pair new device**: put the new sensor, button, switch or valve in
  pairing mode, then press the *Pair new device* button of the hub. The hub
  searches for devices in pairing mode for as long as it announces, about
  half a minute, and pairs those it finds. The device appears with its
  entities once the hub has paired it, without a reload. A device paired
  from the Tapo app appears the same way, at the next read of the hub.
- **Unpair device**: the *Unpair device* button of a device paired with a
  hub, disabled by default, makes the hub forget it; the device then leaves
  Home Assistant at once. To use it again, pair it again.
- A camera or doorbell paired with a camera hub has no *Unpair device*
  button: it is removed from the hub in the Tapo app. Its device then stays
  in Home Assistant, linked to no hub, since the camera may still be used on
  its own: with its own entry, it goes on with what that entry provides;
  without one, it has no entity, and you can delete it, add it on its own, or
  pair it again (see
  [A camera added on its own and through its hub](#a-camera-added-on-its-own-and-through-its-hub)).

Details: [pairing and unpairing on a smart hub](../devices/hubs.md#pairing-and-unpairing),
[pairing and unpairing on a camera hub](../devices/camera-hubs.md#pairing-and-unpairing).

## Deleting a device

A single device is deleted with **Remove device** in the **⋮** menu of its
page, in **Settings → Devices & services → Devices** (the **Delete** of the
menu of an entry removes the whole entry, see
[Removing an entry](#removing-an-entry)). Home Assistant refuses it as long
as something would bring the device back at once: a hub that lists it, or an
entry it stands for. The message names the device and tells what to do:

| Message | Device | What to do |
|---|---|---|
| *… is listed by …: detach it from the hub in the Tapo app, then delete its config entry* | A camera or doorbell with an entry of its own, which a hub lists | To remove it from Home Assistant, remove it from the hub in the Tapo app, then delete its entry. To keep it through the hub only, delete its entry alone |
| *… is still paired with …: unpair it from the hub in the Tapo app, …* | A battery camera or doorbell the hub relays | Remove it from the hub in the Tapo app; its device then stays without entities and can be deleted |
| *… still lists …: remove it from the hub in the Tapo app, …* | A camera or doorbell on your Wi-Fi that a hub lists, or one that another hub lists | The same |
| *… is still paired with …: unpair it with its Unpair device button or in the Tapo app, …* | A sensor, button, switch or valve | Unpair it; it then leaves Home Assistant by itself |
| *… stands for its config entry and cannot be deleted on its own: delete the config entry instead* | A device added with an entry, a hub included; also a camera whose own entry is disabled, cannot reach it or has never connected, once its hub no longer lists it | Delete the entry (see [Removing an entry](#removing-an-entry)) |

- What a hub lists is known from its latest list. While the hub is offline or
  its entry is not running, the devices it listed last are still refused; for
  a hub that is gone for good, delete its entry.
- A sensor, button, switch or valve that the hub stopped listing leaves Home
  Assistant by itself after about 15 seconds, once 3 complete lists of the hub
  in a row miss it, and can be deleted before. A camera or doorbell the hub
  stopped listing never leaves by itself: delete it when you do not need it.
- A device can also be deleted while the latest list of its hub was cut short
  or refused, since the hub then does not tell whether it lists it. It comes
  back, with its entities, when a complete list holds it.
- The repair issues of a device are deleted with it.
- Home Assistant itself refuses the deletion of the devices of an entry that
  was already disabled when it started: enable the entry, or delete it.

Details: [device registry](../integration/architecture.md#device-registry),
[device registry of a camera hub](../devices/camera-hubs.md#device-registry).

## Removing an entry

1. Go to **Settings → Devices & services → Tapo / Kasa**.
2. Open the **⋮** menu of the entry and select **Delete**.

Home Assistant asks you to confirm that the devices and entities will be
permanently deleted. It shows this text for every integration: the device of a
camera that a hub still lists stays, as described here.

The devices and entities of the entry, those of the devices paired with a
hub included, are removed, together with its repair issues, its cached
recordings and the record it keeps of the cameras and doorbells its hub
lists. A camera or doorbell reached both ways keeps its device:

- deleting its own entry gives the device back to the hub that lists it;
- deleting the entry of the hub leaves the device to its own entry, even when
  that entry is disabled or cannot reach the camera;
- deleting the entry of the hub gives a camera without an entry of its own to
  another hub set up here that lists it.

Home Assistant remembers what a deleted entry had for 30 days: when you add
the same camera, doorbell, chime or hub again within that time, its devices
and entities come back with their IDs, names and areas.

Nothing is changed on the device: its settings stay as they were last
written, the devices paired with a hub stay paired with it, and the camera
account and **Third-party compatibility** stay as they are in the Tapo app,
where you can remove or disable them if nothing else uses them.

To remove the integration itself, uninstall it from the Marketplace, or
delete the `custom_components/tapo_kasa` folder for a manual installation,
and restart Home Assistant.

Details: [setup, unload and removal](../integration/architecture.md#setup-unload-and-removal).
