# Troubleshooting

This page goes through the messages, repair issues and symptoms you may meet,
with what they mean and what to do.

## Adding a device

The device cannot be found or added:

- *The device is unreachable or did not answer in time*: check the address
  of the device and that the [network ports](configuration.md#network-ports)
  it uses are not blocked between Home Assistant and the device, by a
  firewall or a separate VLAN. An offer under *Discovered* keeps the address
  the device had when it was found, the one its confirmation shows, even when
  the device takes another one while the offer waits. If the Tapo app shows
  another address, leave that offer aside and add the device by its current
  IP address (see [Adding a device](configuration.md#adding-a-device), which
  tells how to find that address, and what to select while other offers
  wait): the offer disappears once the device is added.
- *The device or its login scheme is not supported*: the device is not one of
  the [supported devices](devices.md), or announces a login scheme the
  integration does not speak. Update its firmware with the Tapo app and try
  again. When an offer under *Discovered* ends with this message although the
  model is supported, another device answered at that address: close it, and
  add the camera by the IP address the Tapo app shows for it (see
  [Adding a device](configuration.md#adding-a-device), which tells how to find
  that address, and what to select while other offers wait).
- *The device is already configured*: the device already has an entry, which
  then uses the address entered. For a camera whose entry you disabled,
  enable that entry: **Show disabled integrations**, in the menu at the top
  right of **Settings → Devices & services**, brings it up.
- Automatic discovery relies on the DHCP discovery of Home Assistant, part
  of its default configuration; devices on another subnet, or announcing
  another host name than their model, are not discovered and must be added
  by address (see [Automatic discovery](configuration.md#automatic-discovery)).
- *The device at this address is not the one of this entry*, when you
  reconfigure an entry: the address entered leads to another device; enter the
  address of the device of the entry, or add the other device as a new entry.
- **Check the device first**, after you confirm a discovered device: see
  [Automatic discovery](configuration.md#automatic-discovery) for what to
  compare before you enter your password.

Details: [identification without UDP](../protocols/discovery.md#identification-without-udp),
[DHCP host names](../protocols/discovery.md#dhcp-host-names) and
[what happens to an unsupported device](../devices/README.md#what-happens-to-an-unsupported-device).

## A camera the hub lists is not offered

The entry of a camera hub offers the cameras it lists under *Discovered* (see
[Cameras a hub lists](configuration.md#cameras-a-hub-lists)). For one that is
not there, the quickest way is to add it by its address, with **Add
integration → Tapo / Kasa** and its IP address (see
[Adding a device](configuration.md#adding-a-device), which tells how to find
that address, and what to select while other offers wait): the result is the
same. Otherwise, go through these causes:

- **None of your cameras shows under the hub at all**: some hub firmware does
  not give Home Assistant the list of its cameras. Unconfirmed: which
  firmware; one H500 on firmware 1.3.18 did not. Nothing is searched for then.
  Update the hub in the Tapo app, reload its entry (**⋮ → Reload**), and add
  each camera by its IP address meanwhile. How to tell it for certain is under
  [Devices paired with a hub](#devices-paired-with-a-hub).
- **It needs no offer**: a battery camera or doorbell an H200 relays by radio
  already has everything through the hub. Only the cameras on your Wi-Fi,
  which show at most the three diagnostic sensors under the hub, are offered.
- **It has an entry**: one you disabled is shown with **Show disabled
  integrations**, in the menu at the top right of **Settings → Devices &
  services**.
- **You ignored its offer**: in the same menu, select **Show ignored
  integrations**, then **Stop ignoring** on the camera.
- **An earlier offer ended without an entry**, for example because the
  camera did not answer: the offer is not repeated. Reload the entry of the
  hub (**⋮ → Reload**).
- **It is a battery camera**: asleep, it can only answer every second search.
  Unconfirmed: that it answers at all while it is attached to a hub (see
  [Known limitations](limitations.md#hubs-and-paired-devices)). Wait half an
  hour, or 6 hours when the hub is on another network than Home Assistant. If
  it is still not offered, add it by its address.
- **The search does not cover its network**: it covers the networks Home
  Assistant is on and, when the hub is on none of them, the addresses next to
  the one of the hub. A camera anywhere else is not found, but can be added by
  its address as long as Home Assistant reaches it. If Home Assistant has
  several network adapters, only those enabled under **Settings → System →
  Network** count: clear **Autoconfigure** there, select the adapter of your
  cameras as well as the one already in use, then restart Home Assistant, as
  that page asks. In a container without host networking, Home Assistant is on
  none of the networks of your home, so only the addresses next to the hub are
  searched.
- **A firewall stands between Home Assistant and the cameras**, as with a
  separate VLAN: allow the UDP ports 20002 and 20004 from Home Assistant to
  the cameras, and their answers. The
  [ports of a camera](configuration.md#network-ports) must be open too for it
  to be added.
- **The camera is kept apart from the rest of the network**, by a guest
  network or the isolation of the Wi-Fi clients: it can neither be found nor
  added. Move it to the network of Home Assistant.
- **The hub was added with a host name** and is on another network: the
  addresses next to it are not searched.
- **Two devices answer with the same MAC address**, as when a camera answers
  through two addresses: both answers are ignored. Give the camera a fixed
  address in your router (a DHCP reservation), then add it by that address.
- **The search fails**: the warning *Could not search the network for the
  cameras … lists*, logged once per setup of the hub, means that Home
  Assistant could not send it. Check that its host is connected to the
  network and that nothing on it blocks outgoing UDP broadcasts. With
  [debug logging](#debug-logs) on, the message *The search was not sent: …*
  gives the cause the system told.

To see what the search does, enable [debug logging](#debug-logs) and reload
the entry of the hub:

| Debug message | Meaning |
|---|---|
| *Searching the network for … cameras … lists* | A search starts for that number of cameras |
| *… devices answered the search of the cameras … lists* | How many devices of any kind answered |
| *Offering to set up …, which … lists, on its own* | The camera is offered |
| *Nothing to offer for an answer of a device … lists* | It answered, and has an entry or an offer already, or needs no offer, as a battery camera the hub relays |
| *Ignoring an answer for a device … lists, which does not match it* | A device answered with the MAC address of the camera but as another model: add the camera by its address |
| *Offering to set up a … found on the network* | Another device without an entry is offered |
| *Offering no other device found on the network …* | 32 other devices were offered since the hub was set up; the cameras the hub lists still are |

The diagnostics of the hub tell the same under `camera_search`: how many
cameras the search still waits for (`waiting`), how many it found (`found`),
how many other devices it offered (`others`), and when it last ran. For each
device the hub lists, `found_on_network` tells whether the search offered it
since the entry of the hub was set up, and no entry has it since.

Details: [the search of the cameras a hub lists](../integration/architecture.md#camera-search),
[battery devices asleep](../protocols/discovery.md#battery-devices-asleep),
[one device per product](../devices/camera-hubs.md#one-device-per-product).

## Credentials and logins

Credentials refused:

- *The device refused the credentials*: use the password of the TP-Link
  account the device is registered to, the one you sign in to the Tapo app
  with, not the one of the camera account. A chime or a smart hub without
  cameras (H100, H110, KH100) takes the e-mail address of that account too,
  written exactly as in the Tapo app. For a camera, a doorbell or a hub, also
  check that **Third-party compatibility** is enabled in the Tapo app, under
  **Me → Third-Party Services → Third-Party Compatibility** (**Me → Tapo Lab**
  on older app versions).
- When the device refuses the stored credentials later, for example after a
  password change, a reauthentication is offered in **Settings → Devices &
  services** (see
  [Reauthentication and reconfiguration](configuration.md#reauthentication-and-reconfiguration)).
  From that refusal on, the entry sends the device no other login until it
  is reloaded, as a reauthentication or a reconfiguration does, so that
  repeated refused logins do not make the device suspend its logins. The
  reauthentication form also reminds you of **Third-party compatibility**:
  a camera, a doorbell or a hub on which it is off may refuse the password
  itself.

Login not finished:

- *The device did not finish the login, most often because another app was
  logging in at the same moment*: when two logins overlap, the device may let
  only one of them through. Your password is not in question, and no
  reauthentication is asked for.
- While you add or reconfigure a device, close the Tapo app and any other
  program that uses the device, wait a few seconds, then send the form again.
- A configured entry tries again by itself, usually about half a minute later.
  An action that failed with this message is not sent again later: repeat it.
- If it keeps happening, look for what logs in to the device all the time:
  another integration, another Home Assistant or a script.

Logins suspended:

- *The device suspended logins after too many failed attempts, try again in
  N min*, or repair *… suspended logins*: devices lock their login for a
  while, about 30 minutes, after a few refused attempts. Wait for the time
  shown before trying again. A configured entry waits by itself and retries
  once the device accepts logins again, and the repair disappears then.
- Make sure no other application, such as another integration or a script,
  tries to log in to the device with an old password.

Details: [crossed logins](../protocols/camera-channel.md#crossed-logins),
[lockout of the camera channel](../protocols/camera-channel.md#lockout),
[lockout of the SPAKE2+ login](../protocols/tpap.md#lockout) and
[login guard and suspended logins](../protocols/transports.md#login-guard-and-suspended-logins).

## Repair issues

Repair issues show at the top of **Settings**, and under **Settings → System →
Repairs**. Open one to read what to do.

Local applications turned away, error *The device turns local applications
away* or repair *… refuses the login of Home Assistant*:

- The device turns away every application other than the Tapo app, whatever
  the password. The repair is raised at the first such refusal, at setup as
  later.
- In the Tapo app, with the device online, turn **Third-Party
  Compatibility** on under **Me → Third-Party Services**, or off and on
  again if it is already on; restart the device if it still refuses.
- A configured entry tries again by itself, less and less often; the repair
  disappears at the next successful login. No reauthentication is asked for,
  since the credentials are not in question.
- An error code -40211 in a debug log is not a fault by itself: firmware that
  moved to a newer login answers the earlier one that way. The integration
  then asks the device how it logs in, and switches by itself.

Login scheme changed, error *The device moved to another login scheme* or
repair *… changed its login scheme*:

- After a firmware update, the device no longer accepts the login it was set
  up with, and the integration could not log in with the new one either, at
  two setup attempts since the last successful login, since a device that is
  starting may not offer its new login yet.
- Update the integration, check the account in the Tapo app, then
  reconfigure the address of the device so that it is identified again. The
  repair disappears at the next successful login.
- A device whose address offers a weaker login than the one it used, as older
  firmware does, is refused the same way, so that the password is never sent
  in a weaker form to whatever answers at that address. Check first that the
  address is the one of your device. If it is, reconfiguring it does not
  help: update the firmware of the device in the Tapo app, or delete its
  entry and add the device again.

Repair *… is unreachable*: a device on mains power reached directly has not
answered for 2 hours, or the setup of an entry has kept failing for 2 hours
because its device does not answer. Check that it is powered on and
connected, and reconfigure the address of the entry if it changed. The
repair disappears once the device answers again. When another device answers at
the address of the entry, the error of the entry tells it: see
[Unavailable entities and refused actions](#unavailable-entities-and-refused-actions).

Repair *The storage of … needs attention*: the device reports a problem with
its SD card or its built-in storage (an H500 has the latter), so its
recordings may not be saved. Check the storage in the Tapo app. If it is an SD
card, format or replace it. The repair disappears once the storage is healthy
again.

The repair *… suspended logins* is described under
[Credentials and logins](#credentials-and-logins), and the repairs
*Detections of … are not received*, *Some detections of … may be missed* and
*Detection sensors of … are disabled* under [Detections](#detections).

Details: [third-party compatibility of a camera](../protocols/camera-channel.md#third-party-compatibility-in-the-tapo-app),
[third-party compatibility of a smart hub](../devices/hubs.md#third-party-compatibility),
[identification again after a firmware update](../protocols/discovery.md#identification-again-after-a-firmware-update),
[how the integration follows a change of scheme](../protocols/tpap.md#how-the-integration-follows-a-change-of-scheme),
[memory card](../devices/cameras/storage-and-recordings.md#memory-card) and
[repairs](../integration/architecture.md#repairs).

## Camera account and streams

Camera account refused or stream not opened:

- *The device refused the camera account, check its username and password …*:
  they are the ones created in the Tapo app, in the settings of the device,
  under **Advanced settings → Camera account**, not those of your TP-Link
  account.
- *The device refused the camera account, check it in the Tapo app and
  reconfigure the entry*: the account was changed or deleted in the Tapo app.
  Enter the new one with **⋮ → Reconfigure**: the live video then asks the camera
  at once. Otherwise it asks again after a minute, then 5, then every 15, since a
  camera counts the wrong logins. If you only put the account right in the Tapo
  app, reload the entry with **⋮ → Reload** so as not to wait. If the account is
  the right one, restart the camera: a few refuse it until then.
- *The camera locked its video after too many failed logins …*: the camera
  refuses everybody for a while, even with the right account. Another program may
  be the cause: a recorder, or another Home Assistant, that still uses an old
  password.
  1. Stop that program, or give it the right camera account.
  2. Restart the camera with its *Restart* button or by its power supply.
  3. If the account of the camera changed, enter it with **⋮ → Reconfigure**. A
     locked camera refuses that form as well, so restart the camera first.

  Open the live video again once the camera has restarted. Without a restart,
  the lock often lasts half an hour, sometimes much longer. Home Assistant then
  asks the camera after 5 minutes, then 10, 20, and every 40, so as not to
  prolong the lock.
- *The device turned the connection down, and may have locked its video …*, when
  you enter the camera account: follow the first two steps above, then send the
  form again.
  If a restart changes nothing, create the camera account anew in the Tapo app.
- *The video stream of the device could not be opened*: check that the
  camera account exists and that port 554 of the device is reachable; a
  camera already streaming to several viewers may refuse another one.
- *The camera serves too many viewers already …*: the camera has no place
  left, because something else watches it. Close the Tapo app, and look for a
  recorder or another program that plays the address of the camera itself, for
  a dashboard that shows the *SD stream* or *Second lens* camera of the same
  device, and for one of its cameras set to preload its stream. The video
  comes back by itself once a place is free: within a few seconds over WebRTC.
  Over HLS, and for a camera set to preload its stream, Home Assistant waits
  longer after each try: it may take half a minute, and more than a minute when
  the camera was full for long. If the page shows an error, close the video and
  open it again. If nothing else plays its video, look at what records the
  camera. TP-Link states that a cloud subscription takes one of the places, and
  that only two of these work together: the cloud storage, the recording on a
  memory card or a hub, and a program that reads the video over your network,
  as Home Assistant does. Turn one of the first two off in the Tapo app.
- *The camera opened its video but sends no picture …*: the camera accepts
  the connection, then stays silent. The video is asked for again by itself
  while somebody watches, and comes back as above. If it does not, restart the
  camera with its *Restart* button or by its power supply.
- *Home Assistant could not open the local port of the live video: …*, on an
  entry that shows *Failed setup, will retry*: the system refused a port to
  Home Assistant, for the reason given. The setup is tried again by itself; if
  it goes on, restart the machine.
- The warning *Live video … of … is not received: …* in the log ends with the
  reason:
  - *The device serves no more viewers*: see *The camera serves too many
    viewers already* above.
  - *The device locked its video after refused logins*: see *The camera locked
    its video after too many failed logins* above.
  - *The device sends no picture*: see *The camera opened its video but sends
    no picture* above.
  - *DESCRIBE failed with code 401*, or *403*: see *The device refused the
    camera account* above.
  - *Connection refused by the device*, *No answer from the device within the
    time limit* or *Connection to the device failed*: the camera is off,
    restarting or out of reach, or its port 554 is blocked. Check its power
    supply and its Wi-Fi signal.
  - *Unexpected answer from the device*: the camera does not describe its video,
    or describes one the integration cannot read. Restart it, and
    [report it](#reporting-a-problem) if the warning comes back.
- The live video freezes or stops: something else probably watches the camera,
  see *The camera serves too many viewers already* above. A camera also drops
  a stream by itself now and then: the video is asked for again after one
  second, then at longer intervals, up to five seconds. If it keeps freezing,
  check the Wi-Fi signal of the camera.
- The live video has no sound: Home Assistant plays it over HLS, which leaves
  the sound out, because the browser does not play its format or does not reach
  Home Assistant over WebRTC. This is common away from home, and with the H.265
  video of 4K cameras in Firefox, or in a browser older than Chrome 136 or
  Safari 18: enable the *SD stream* camera and show that one. A WebRTC server
  that runs on another machine than Home Assistant cannot read the live video
  either.
- The live video is black, or shows a still picture that tells of it: *Privacy
  mode* is on. Switch it off, and the view comes back by itself. What it shows
  depends on the camera: black on a C260 and a C216, a still picture on a C200
  and a C225. A C225 (hardware 2.0) on firmware 1.0.7 stops its video instead:
  update its firmware.
- *Camera … is off* in the log, and a live video that does not open: *Privacy
  mode* is on, which turns the camera off in Home Assistant. Switch it off, then
  close the video and open it again.
- *The camera gave no picture, try again later*: neither the media service of
  the device nor its stream gave a still. The device is asked again after one
  minute, or ten for a battery camera.
- *Fill in both the username and the password, or leave both empty*: the
  camera account takes both fields, or none.

Details: [RTSP account](../protocols/media.md#account),
[RTSP sessions and limits](../protocols/media.md#sessions-limits-and-transport),
[errors of the live video](../protocols/media.md#errors-of-the-live-video)
and [accounts of a camera](../devices/cameras/system.md#accounts-of-a-camera).

## Recordings

A recording that does not open or play:

- *The media identifier does not name a recording of a device* or *The device
  no longer lists this recording*: the link is out of date, or the device
  wrote over the recording since. Pick the recording again in the media
  browser.
- *The device of the recordings is not available*: the entry of the device is
  not running, or another entry shows the device meanwhile, as when a camera
  goes from its hub to its own entry. Open **Media → Tapo / Kasa** again once
  the device is available.
- *The device does not play back its recordings* or *The device has no
  recordings*: check in the Tapo app that a memory card is inserted, and that
  the device records to it.
- *The hub lists no recordings for the camera: if it is busy with another app,
  try again in a minute*: a hub that was just searched at length answers as if
  it held nothing. If the message stays, check in the Tapo app that a memory
  card is inserted in the hub, and that the camera records.
- *The hub lists no older recordings for the camera: if it is busy with another
  app, try again in a minute*: if the message stays, nothing older was recorded.
- Some days of a camera paired with a hub are missing: another app was
  searching the hub at the same time. Open the camera again a minute later.
- *The recording is still being written, try again once it ends*: wait for its
  end.
- A warning *Could not read a recording of …* in the log gives the reason the
  download stopped, often a device out of reach or busy with other streams:
  try again. *Could not convert a recording of …* gives the error of FFmpeg:
  check that FFmpeg is installed and that the disk has free space.
- While another device answers at the address of the entry, no recording is
  listed or read from it, and the player gets the HTTP error 503; a recording
  Home Assistant converted before can still be played. See
  [Unavailable entities and refused actions](#unavailable-entities-and-refused-actions).

Details: [media source and recordings view](../devices/cameras/storage-and-recordings.md#media-source-and-recordings-view)
and [recording view](../protocols/media.md#recording-view).

## Detections

Repair *Detections of … are not received*: it is raised once every attempt to
receive the detections has failed for two minutes or more, or after five
minutes when the device closes each request instead. Their sensors stay
unavailable meanwhile, and the repair disappears by itself once they are
received again. While the whole device is out of reach, its detections are
missing for that reason and this repair is not raised: they come back with the
device. The description of the repair gives the reason:

- the camera account is refused: check it in the Tapo app, then reconfigure
  the camera account of the entry with the same username and password. When Home
  Assistant accepts them and the repair is still there ten minutes later, the
  account is right: update the firmware of the camera in the Tapo app. Two C216,
  on firmware 1.3.1 and 1.3.2, refuse the right account this way, and a restart
  does not help;
- the device does not offer its detections through ONVIF: update its
  firmware;
- the device cannot be reached on its ONVIF port: check that it is powered
  and connected, and that port 2020 is not blocked;
- the device keeps refusing the subscription: restart the device;
- the device closes every request without an answer: see below.

When the device closes every request for its detections:

1. Turn off *Privacy mode*, turn on *Motion detection*, then walk in front of
   the camera. Some cameras, such as a C220, only answer when something moves:
   the repair can then show after a restart of Home Assistant or a new firmware,
   until the first detection.
2. Look for another Home Assistant, another integration, a video recorder or a
   monitoring app connected to the device, and keep only one of them.
3. Restart the device and update its firmware in the Tapo app.

If nothing changes, the firmware is the likely cause. A C230 (hardware 1) on
firmware 1.9.1 does so, and no version that corrects it is known. Wait for the
next one, or disable the detection sensors of the device to stop the requests.

Repair *Some detections of … may be missed*: something else seems to receive
the detections of the device too. Some cameras, such as a C260, give each
detection to a single receiver. Here, some then arrive late, are missed or stay
on too long.

1. Look for another Home Assistant, another integration, a video recorder or a
   monitoring app connected to the device. A test installation, or an old one
   still running, counts too.
2. Keep only one of them. To keep the other one, disable all the detection
   sensors of the device in Home Assistant.
3. If you find none, restart the device.

- The repair comes 10 to 20 minutes after something else started to receive the
  detections: the device then keeps turning requests of Home Assistant away, or
  leaving them without an answer. It does not come when this only happens now
  and then, as on a poor network. A restart of Home Assistant, even after a
  power cut, does not raise it.
- It disappears by itself 10 to 20 minutes after the other receiver has gone. A
  receiver that was stopped abruptly can still count for several minutes before
  that.
- The hub the camera is paired with does not count as another receiver, as
  measured on an H500 with a C260.
- The sensors stay available meanwhile, since a part of the detections still
  arrives. Do not rely on them for an alarm until the repair has gone.

Repair *Detection sensors of … are disabled*: the detections it lists are turned
on, but their sensors are disabled, so Home Assistant does not show them. There
are two causes:

- The sensor was already disabled when the camera was added, and Home Assistant
  never enables an entity by itself afterwards.
- The new entities of the camera were left disabled, and only the switch of the
  detection was enabled since.

Opening the repair gives two choices:

- **Enable these sensors** enables all the sensors of the list. Home Assistant
  then reloads the camera by itself after about half a minute, and shows them.
- **Ignore** hides the repair, after a restart of Home Assistant too. It is
  shown again when you turn one of the listed detections off, then on again.

What the list holds:

- It follows what you do: a sensor leaves it once it is enabled, or once its
  detection is turned off. The repair disappears with the last one.
- A sensor you disabled yourself is never listed. To show it again, enable it
  from its settings (see [entities](entities.md)).
- The sensors whose detection has no switch, such as *Intrusion* and *Package
  pickup*, are never listed either.

The detection sensors stay unavailable, or no detection comes, although the
camera works in the Tapo app: update its firmware there. A C200 (hardware 3) gave
no detection any more on firmware 1.9.2, and gives them again on 1.9.4.

A detection sensor shows *Unknown*:

- The detection is turned off. Turn on its switch on the page of the device,
  such as *Motion detection* for *Motion*, or turn it on in the Tapo app.

A detection sensor stays on after everybody left:

- The camera gave the end of the detection to something else, or a request was
  lost on the network. With a camera that keeps repeating a detection while it
  lasts, as a C260 does, the sensor turns off by itself: usually within a
  minute, or later while something else receives its detections.
- With another camera, or for the first detection after a restart, the sensor
  can stay on until the end of the next detection. To turn it off at once,
  reload the entry (**⋮ → Reload**).
- If it happens again, look for another receiver as above, even without the
  repair.

Details: [how the integration subscribes to detections](../protocols/events.md#how-the-integration-subscribes),
[another client](../protocols/events.md#another-client),
[end by silence](../protocols/events.md#end-by-silence)
and [faults and errors of the ONVIF service](../protocols/events.md#faults-and-errors).

## Doorbell rings

Doorbell rings not received:

- Pair a chime or a hub with the doorbell in the Tapo app. Without one, a D205,
  a D235 and a D260 announce nothing to Home Assistant, although the Tapo app
  gets every press. You can unplug the chime afterwards. TP-Link lists the
  H100, the H110, the H200 and the H500 on recent firmware as hubs that ring
  for a doorbell, and not the KH100. For a D230 paired with an H500, TP-Link
  states that the hub also has to be added as a chime of the doorbell.
- Check that the announcements reach Home Assistant: a firewall on its host, a
  separate VLAN, a guest network, an access point that filters broadcasts, or a
  container without host networking can block them. A chime that rings does not
  prove that they do: it can get its signal through the internet.
- After a restart of Home Assistant or a reload of the entry, the rings are
  only heard once the doorbell, or its hub, has answered. If the entry shows an
  error, solve it first.
- The address of the doorbell changed, and its entry still has the earlier one:
  select **⋮ → Reconfigure → Address of the device**.
- Unconfirmed: a doorbell that joined the Wi-Fi of its hub rather than yours
  (*Wi-Fi Backup*) may not be heard. Look in your router whether the doorbell
  is still connected to it.
- A warning *Doorbell rings cannot be received on UDP port 20005* in the log
  means the port could not be opened, usually because another program holds it
  without sharing it. Rings are then only looked for when the doorbell is read,
  and most are missed (see [Doorbell rings](limitations.md#doorbell-rings)).
  The programs that share the port, as Home Assistant does, each receive every
  ring. A warning *Doorbell ring listener lost its socket* means the port was
  lost while running. In both cases Home Assistant tries again every 30
  seconds. After the first warning, *Doorbell rings are received again on UDP
  port 20005* tells, at info level, that it succeeded for every doorbell.
- A warning *Ring announced by … is lost: none of its doorbells (…) reports it
  as its last alarm* means a hub with several doorbells announced a ring, and
  that none of them reports it: the announcement does not tell which doorbell
  rang, and the rings announced through the hub are lost. No doorbell was seen
  to report its rings in its last alarm so far. The warning is logged once
  while the entry is loaded.

The Tapo app no longer tells the presses on your phone since Home Assistant is
connected:

- This happened to a D225, a D235 and a TD25 kept awake (the "always on" mode
  of the Tapo app) while a program read their video or their detections.
  TP-Link states that firmware 1.1.16 corrects it: update the doorbell in the
  Tapo app.

Details: [ring announcement](../devices/doorbells.md#ring-announcement-on-udp-port-20005),
[a chime that rings while Home Assistant hears nothing](../devices/doorbells.md#a-chime-that-rings-while-home-assistant-hears-nothing)
and [how the integration receives rings](../protocols/events.md#how-the-integration-receives-rings).

## Devices paired with a hub

A camera with an entry of its own:

- **Its own entry shows an error, and the camera is shown through the hub**:
  *… relays this device through its own radio link, so it cannot be reached
  on the network: it is shown through … until it joins the network again*. A
  battery camera or doorbell that talks to its hub over the radio leaves your
  Wi-Fi network. There is nothing to repair: the hub shows what it relays,
  and the entry takes the camera back when it reaches it again. If the camera
  stays with the hub for good, disable or delete its own entry.
- **Its own entry fails, and the hub does not take it over**: a hub only shows
  in full the battery cameras it relays. A camera on your Wi-Fi, as those of
  an H500, keeps the three diagnostic sensors of the hub, and the rest is
  unavailable until its own entry reaches it: check its power, its network and
  its address. When that entry has never connected to the camera, the camera
  stays with the hub, with the three diagnostic sensors alone, and its other
  entities appear once the entry connects.
- **It shows as disabled although its own entry is enabled**: the entry of the
  hub is disabled, and the hub was the one showing the camera, since its own
  entry cannot reach it. Enable the entry of the hub, or restore the
  connection of the camera to your network: its own entry then takes it back,
  enabled.
- **Entities unavailable for a moment** after you added, disabled, enabled or
  deleted the entry of the camera: they change hands, for up to a minute. With
  [debug logging](#debug-logs) on, the log tells it: *Handing … to its own
  entry …*, *Taking … back from its own entry …*, *Handing … back to …, which
  lists it*.
- *Could not hand … back to …, so its device leaves with its entry*: the
  entry of the camera, or the one of its hub, was deleted, and Home Assistant
  refused to give the device to the other one, which already has a device
  known the same way. The camera shows on that other device from the next read
  of the hub, or from the next setup of the entry of the camera. Its entities
  get back the entity IDs they had when these are free; set the name and the
  area of the device again if needed.

A device that is missing, empty or shown twice:

- **A camera on your Wi-Fi that looks empty under its hub**, as those of an
  H500 and those that record on an H200, is normal: its three diagnostic
  sensors are disabled, and its page shows *+3 disabled entities* (see
  [How entities are created](entities.md#how-entities-are-created) to enable
  them). For everything else, add it on its own, from its offer under
  *Discovered* or by its address (see
  [Cameras a hub lists](configuration.md#cameras-a-hub-lists)).
- **A camera or doorbell with no entity at all**, not even a disabled one: its
  hub stopped listing it, as after it was unpaired in the Tapo app. Its device
  is kept so that you can use it on its own: delete it, add the camera by its
  address, or pair it with a hub again.
- **A hub that was replaced, or that is gone**: add the new hub, pair the
  cameras and doorbells with it, then delete the entry of the earlier one.
  The cameras and doorbells are the same devices, with their names and areas,
  and the entity IDs of the entities the new hub provides as well. The
  sensors, buttons, switches and valves paired with another hub are new
  devices.
- **A camera that two hubs list is shown by one of them**: the first one
  keeps it. A hub that is only unplugged keeps its cameras: disable or delete
  its entry, or restart Home Assistant, for the other hub to show them. When
  the other hub is connected as you delete the entry, it takes them at once,
  with their areas, names and labels, and the entity IDs of the entities it
  provides as well.
- **A camera paired again that does not come back at once**: the hub may still
  list it under its earlier identifier, which it drops first, a minute or two
  later (see [Hubs and paired devices](limitations.md#hubs-and-paired-devices)).
  With [debug logging](#debug-logs) on, the log then tells *Showing … again
  once … drops its earlier listing*. If the camera still does not show an hour
  later, reload the entry of the hub.
- *… has … devices in Home Assistant, … keeps the one it owns: the others can
  be deleted*: a warning about one product with several devices, as when a
  camera was paired again and got a new device. The integration deletes none
  of them by itself. Open the devices of that name, and delete the one whose
  entities are all unavailable; the deletion of the one in use is refused.
- *Could not move … to …, which already has a device known the same way:
  delete the one no longer used*: a camera that changes hands already has a
  device in the entry it goes to. Delete the device you do not use, then
  reload that entry.
- *Devices … lists wait to be added …*: a hub that suddenly lists more than
  64 devices new to Home Assistant within 24 hours has the others added
  later, by itself.

A device that cannot be deleted or unpaired:

- **Remove device** is refused with a message that names the device: the table
  under [Deleting a device](configuration.md#deleting-a-device) tells what to do
  for each one. In short, a device a hub lists is removed from the hub first,
  in the Tapo app.
- *The device is no longer paired with its hub and can be deleted from its
  device page*, from the *Unpair device* button: the hub forgot the device
  meanwhile. It leaves by itself after about 15 seconds, or can be deleted at
  once.

The entry of the hub and its lists:

- *The hub reports the device as offline*: the device is out of reach of the
  radio of its hub, or its battery is flat. Its entities stay unavailable
  until the hub lists it within reach again. With [debug logging](#debug-logs)
  on, the log tells when a device goes out of reach and comes back.
- *The stored list of the cameras and doorbells of the hub could not be read:
  check the disk and the permissions of the configuration folder, then try
  again*: the integration keeps, for each hub, a file of the cameras and
  doorbells it listed, in the `.storage` folder of Home Assistant. The entry
  of the hub waits and tries again by itself, and nothing is deleted
  meanwhile. Check the free space, the health of the disk and the owner of
  the folder, or restore a backup. The same message shows when a later version
  of the integration wrote the file: install that version again.
- *Could not store which cameras and doorbells … lists, which is tried again
  at its next refresh*: the same file could not be written. Everything goes
  on, and the message is logged once until it succeeds. Check the disk before
  you restart Home Assistant.
- **None of the cameras on your Wi-Fi shows under the hub**: some hub firmware
  does not give Home Assistant the list of its cameras. Update the hub in the
  Tapo app, reload its entry, and add each camera by its IP address meanwhile:
  it then has everything it offers directly, without the three diagnostic
  sensors of the hub. The hub is asked for the list again once its entry is
  reloaded or its firmware changes. For the cameras it listed before, the
  three diagnostic sensors stay unavailable meanwhile, and those without an
  entry of their own can be deleted from their page. To be certain, download
  the diagnostics of the hub (**⋮ → Download diagnostics** on its entry), open
  the file with a text editor and look for `general_list`: `null`, or
  `"refused": true` in it, means that this firmware does not give the list.
  With `"refused": false`, the hub gave the list if `complete` is `true`;
  otherwise it failed for another reason, and is asked for again by itself.

Pairing, events and requests:

- *Pair new device* fails with the reason the hub gives when the hub refuses
  to start the search. A search that fails once started leaves the warning
  *Pairing with … failed* in the log. With [debug logging](#debug-logs) on,
  the log also tells how many devices were paired, or *… found no device in
  pairing mode* when there was none. *The hub is already searching for devices
  to pair*: wait for the end of the current search (see
  [Pairing and unpairing](configuration.md#pairing-and-unpairing)).
- No event fired: the event entities of the sensors and switches are
  disabled by default; enable the one of the device (see
  [How entities are created](entities.md#how-entities-are-created)). A press
  that is read more than 2 minutes after it happened, by the clock of the hub,
  fires no event. When the clock of the hub has just changed and cannot be read
  again, a recent press can be taken for an old one: if that lasts, the warning
  *Time of … not read again* shows in the log. Compare the *Clock offset* sensor
  of the hub, and press *Synchronize clock* if it is far off. Repeated failures
  to read the logs are logged as warnings (see
  [Events of paired devices](limitations.md#events-of-paired-devices)).
- *The valve is in summer mode and does not heat until summer mode is turned
  off in the Tapo app*: turn summer mode off in the Tapo app.
- *The device did not complete the request … its hub relayed*: the hub could
  not reach the device in time, often a sleeping battery device; try again.

Details: [one device per product](../devices/camera-hubs.md#one-device-per-product),
[cameras listed apart](../devices/camera-hubs.md#cameras-listed-apart-getgeneraldevicelist),
[placement of a device](../integration/architecture.md#placement),
[availability of a paired device](../devices/hub-children.md#availability),
[adding and removing paired devices](../devices/hub-children.md#what-the-integration-does-today),
[pairing sequence](../devices/hubs.md#pairing-sequence) and
[reading the log without losing or repeating events](../devices/hubs.md#reading-the-log-without-losing-or-repeating-events).

## Sirens, clock and speaker

- Siren: *The siren has no sound named …* lists a sound the hub does not
  offer (see the *Siren sound* select), *The siren duration must be between
  … and … seconds* gives the range of the hub, and *The siren volume must be
  above 0 on this device* applies to the camera hubs, whose siren has no
  silent level.
- Clock not set: a warning *Clock of … cannot be set* means the entry has no
  camera account, the device serves no ONVIF, or the smart hub does not
  announce a clock that can be set; a warning *Clock of … not set* gives the
  reason the device returned.
- Clock one hour late in summer after a synchronisation: restart the camera
  (the *Restart* button, or the Tapo app), which brings its summer time back.
  Some cameras stop applying it each time their clock is set; only the time
  they show is wrong, not their events nor their recordings. When the camera
  reaches the internet, turn the *Synchronize the clock* option off: it takes
  the time by itself.
- Clock still one hour off after a restart: check the time zone of the device
  in the Tapo app (or with the *Time zone* select). A camera kept off the
  internet may also lose its clock when it restarts: it is then set again at
  once, and stays one hour late until winter time. In any other case, report
  the problem with the diagnostics attached (see
  [Reporting a problem](#reporting-a-problem)).
- Speaker: *The speaker only plays media served by a host over HTTP or
  HTTPS*, or an error about FFmpeg, means the media could not be read or
  converted; try a media source item of the media browser. *The device is
  busy with other streams and cannot play on its speaker, try again later*
  means the device turned the speaker away while it serves other streams,
  such as the Tapo app or a recorder: try again once they end. A warning
  *… stopped playing on its speaker* tells that a playback the device had
  accepted failed on the way, with the reason.

Details: [siren of a smart hub](../devices/hubs.md#siren),
[siren of a camera hub](../devices/cameras/alarm.md#hub-siren),
[setting the clock](../devices/cameras/system.md#setting-the-clock) and
[speaker media player](../protocols/media.md#speaker-media-player).

## Unavailable entities and refused actions

Entities unavailable or actions refused:

- *The device at this address is not the one of this entry: reconfigure the
  entry with the new address of its device*: another device took the address
  of this one, as when the router hands out its addresses anew. What the
  other device answers is not used, and nothing is changed on it: the
  entities are unavailable until the device itself answers, and meanwhile the
  entry serves no live video and no stills, reads no recordings, receives no
  ONVIF detections and does not set the clock. The entry follows its device
  by itself when Home Assistant sees its new address (see
  [Automatic discovery](configuration.md#automatic-discovery)); otherwise,
  select **⋮ → Reconfigure → Address of the device**. A fixed address in your
  router (a DHCP reservation) prevents it. The repair *… is unreachable* is
  raised too after 2 hours, for a device on mains power or for an entry whose
  setup keeps failing.
- The pan and tilt buttons, the presets and the patrol are unavailable while
  privacy mode is on, and the format button while no memory card is
  inserted.
- *The battery is too low to update the firmware*: charge the camera, then
  install the firmware again.
- *The device did not install the new firmware*: the camera restarted, or gave
  up, with the firmware it had. Try again later, or install it with the Tapo
  app.
- *The hub reports the device as offline*: the camera paired with the hub is
  out of its reach.
- Errors such as *The motor of the camera is busy*, *The camera cannot turn
  further in this direction* or *The device refuses this request while
  privacy mode is on* come from the device itself.
- *The device is unreachable or did not answer in time* although the
  device answered before: a device that refuses connections for a moment is
  asked again after 1, 2 and 4 seconds, within the time limit of the
  request; the error only shows when the device still refuses. This also
  applies to a change you ask for, since the device has not received it. A
  change the device may already have made, as when the connection drops before
  its answer, is never sent twice: check the state of the entity, then try
  again.

Details: [privacy mode and the motor](../devices/cameras/ptz.md#privacy-mode-and-the-motor),
[errors of the motor](../devices/cameras/ptz.md#errors) and
[formatting](../devices/cameras/storage-and-recordings.md#formatting).

## Other warnings in the log

Home Assistant puts its own words around the messages of this page. Look up
the message that follows the colon here:

- *Error fetching … data: …*: a device stopped answering. Its entities are
  unavailable, and it is asked again by itself. The *Doorbell* event of a
  doorbell can stay available (see
  [Doorbell rings](limitations.md#doorbell-rings)).
- *Authentication failed while fetching … data: …* and *Config entry … could
  not authenticate: …*: the device refused the password of your TP-Link
  account (see [Credentials and logins](#credentials-and-logins)).
- *Error setting up entry … for tapo_kasa*: the setup of the entry failed. Look
  up the message that follows, or the error of the integration logged just
  before it.
- An entry that shows *Failed setup, will retry* in **Settings → Devices &
  services**, as when its device is off as Home Assistant starts, tries again
  by itself.

The warnings of the integration below show in **Settings → System → Logs**,
and none of them stops it. Those of one subject, such as the doorbell rings,
the clock or the recordings, are described in its section above.

| Warning | Meaning | What to do |
|---|---|---|
| *… is also set up in the … integration, with which it shares the few sessions of the device* | Two integrations drive the same device, which accepts only a few connections at a time | Remove the device from the other integration (see [Moving a device from another integration](configuration.md#moving-a-device-from-another-integration)) |
| *A device suspended its logins without telling for how long, no login is sent to it for 30 minutes* | The device locked its login after a few refused attempts | Wait, and see [Credentials and logins](#credentials-and-logins) |
| *Events of … are not received: the device closes every request without an answer* | The camera has answered no request for its detections for five minutes. The repair *Detections of … are not received* comes with it | Follow the steps of [Detections](#detections) |
| *Events of … are not received: …*, with another reason | A first attempt to receive the detections of a camera failed. It is repeated by itself | Nothing, unless the repair *Detections of … are not received* follows: see [Detections](#detections) |
| *Events of … are shared with another client: some detections arrive late or never* | Something else has received a part of the detections of the camera for 10 to 20 minutes. The repair *Some detections of … may be missed* comes with it | Keep a single receiver: see [Detections](#detections) |
| *Live video … of … is not received: …* | The live video stopped, or did not open, twice in a row, or the camera refused its account or locked its video. The reason follows. Each reason is told once until the entry is set up again | Look up the reason in the list of [Camera account and streams](#camera-account-and-streams) |
| *Pairing with … failed: …* | The search started with *Pair new device* stopped, for the reason given | Check that the hub is available, put the device in pairing mode again, then press the button again |
| *Batches refused by the device, given up for … queries or … seconds*, or the same about *Batches relayed to a child* or *Batches of relays to several children* | The device refused several requests sent at once: they are sent one by one for a while, which is slower | Nothing |
| *Trigger log of … not read: …* or *Trigger logs of the devices paired with … not read: …* | The presses, turns and detections of the devices paired with the hub could not be read twice in a row. They are asked for again by itself | Check that the hub is available. What is older than 2 minutes when the hub answers again is not fired |
| *A trigger log holds 50 new entries or more since it was last read, older ones are not fired* | A paired device reported more than Home Assistant takes at once, as after the hub was out of reach: the latest 50 are kept | Nothing |
| *… refuses pages of 10 trigger log entries, 5 are asked for during 3600 seconds* | The hub gives what its devices report in smaller parts | Nothing |
| *Time of … not read again, trigger log entries are aged by the time it reported before: …* | The hub did not tell its time, which serves to drop the presses that are too old | Nothing if it does not come back. If events are missing, see *No event fired* under [Devices paired with a hub](#devices-paired-with-a-hub) |
| *Device listed by a hub left out, its identifier is malformed* or *Entry of a paired device skipped, its member … is malformed* | The hub describes a paired device in a way the integration cannot read: the device is not shown, or becomes unavailable | Update the hub in the Tapo app. If the device is still missing, [report it](#reporting-a-problem) |
| *… reports detection … by more than 16 properties at once, the oldest forgotten* | The camera reports one detection from more sources than the integration follows: its sensor can turn off too early | [Report it](#reporting-a-problem) |

Details: [error translation](../integration/architecture.md#error-translation).

## Debug logs

- Enable debug logging for the integration to assist diagnosis, from the
  integration page (**Settings → Devices & services → Tapo / Kasa → ⋮ → Enable
  debug logging**), or with the configuration below.
- Messages described as *info* or *debug* are only written while debug logging
  is on, or with the configuration below, and only show in the downloaded log,
  never in the list of the **Logs** page.
- Before the integration is configured, enable it from **Settings → Tools →
  Actions**, with the `logger.set_level` action and the data
  `custom_components.tapo_kasa: debug`, then retry the setup and download the
  log from **Settings → System → Logs → Download logs**.
- Credentials, session keys and the address of the video streams of a device
  never appear in the log, even at debug level. The stream component of Home
  Assistant may write the local address of the live video there, with its key
  hidden.

Example logger configuration in Home Assistant:

<details>
<summary>Logger configuration</summary>

```yaml
logger:
  default: info
  logs:
    custom_components.tapo_kasa: debug
```

</details>

## Reporting a problem

- Download the diagnostics (**Settings → Devices & services → Tapo / Kasa →
  ⋮ → Download diagnostics**) and attach the file to your report, made with
  the problem report form of the repository of the integration.
- The diagnostics hold, for each device of the entry, its model, firmware and
  capabilities, how its refreshes fare, and its answers to the last refresh,
  with the sensitive values masked (see
  [Diagnostics](security-and-privacy.md#diagnostics)); for a camera or doorbell
  with a camera account, how its detections and its live video fare; for a hub,
  also the state of the list of its paired devices and of the list of the cameras
  on your Wi-Fi, with whether it refused that list for good, the devices it lists
  that the integration leaves out, for each device it lists whether it is
  shown, held by another entry, left to another hub or waiting, how the search
  of the cameras it lists fares, and how its trigger logs are read.
- The file is available when the device fails to start too. It then tells the
  state of the entry and the name of the failure under `setup`, and `devices` is
  `null` when the integration could not read the device: attach the
  [debug log](#debug-logs) as well.
- Review the file before posting it publicly.
- Owners of the devices can also help confirm the behaviours still
  unconfirmed: see
  [Helping confirm device behaviours](test-status.md#helping-confirm-device-behaviours).

Details: [diagnostics of the integration](../integration/architecture.md#diagnostics).
