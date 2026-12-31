# Security and privacy

This page tells what the integration sends and to whom, what it stores, and
what the logs, the recordings and the diagnostics may reveal.

## Local communication

- Communication stays within your local network. The integration never
  contacts the TP-Link cloud, and works with devices kept off the internet.
- The only requests that make a device contact the cloud are the firmware
  checks of the firmware entity: the daily check of a camera, a doorbell or
  a camera hub, and the daily read of the firmware offer of a smart hub, a
  chime or a device paired with a hub over its radio, which the device or
  its hub may fetch from the cloud. **Check for updates** sends the same
  request at once.
- Disabling the firmware entity of a device stops its checks, apart from the
  read of the offer of a smart hub, a chime or a paired device when the
  entry starts or the device is paired, sent until the device answers it
  once.
- The identification of a device is sent to its address only. The one thing
  broadcast is the search the entry of a camera hub makes for the cameras it
  lists, which holds no credential, name or identifier of yours (see
  [Discovered devices](#discovered-devices)). When the hub is on another
  network, the same request is also sent one by one to the 253 other addresses
  next to the hub: when the entry of the hub is set up, then every 6 hours,
  and sooner, but never within 15 minutes of the previous time, when another
  camera starts to need it. Nothing is sent once each camera was offered or
  has an entry that works. A pairing search started from Home Assistant runs
  on the radio of the hub only.

Details: [checking with the vendor cloud](../devices/cameras/system.md#checking-with-the-vendor-cloud),
[firmware of a hub and of its devices](../devices/hubs.md#firmware-of-the-hub-and-of-its-children),
[cloud connection and services](../devices/cameras/system.md#cloud-connection-and-services)
and [discovery in the integration](../protocols/discovery.md#status-in-the-integration).

## Stored credentials

Sensitive data stored by Home Assistant in the config entry, and therefore
in its backups:

- The password of the TP-Link account (and its e-mail address for a chime or
  a smart hub). Cameras, doorbells and hubs are controlled as their local
  administrator with this account.
- The camera account, if you choose to store it. It is separate from the
  TP-Link account and can be removed from the device in the Tapo app at any
  time.

Details: [account a camera expects](../protocols/camera-channel.md#account-the-device-expects)
and [account of the owner](../protocols/transports.md#the-account-of-the-owner).

## Discovered devices

Nothing on a local network proves that the device that answers at an address
is the one it says: another device could announce the MAC address of your
camera. The integration limits what such a device could gain:

- Before you confirm a discovered device, it is only sent requests without
  credentials. No login is made for a device you did not confirm, and your
  password is asked for each device you add, never taken from another entry.
- Most devices prove that they know the password of your TP-Link account
  before they receive anything made from it that could be used again. Those
  on older firmware do not: some cameras receive a digest (MD5) of the
  password first, and some devices a digest (SHA-1) of it or the password
  itself. For these, the step **Check the device first** asks you to compare
  the address shown with the one the Tapo app gives for the device: do it,
  and update the firmware of the device when an update is offered. If they
  differ, close the window, leave that offer aside, and add the device by the
  address the Tapo app shows (see
  [Adding a device](configuration.md#adding-a-device)).
- Only answers from private addresses, or from the networks Home Assistant is
  on, are read. A camera a hub lists must answer with the MAC address, the
  kind and the model the hub gives for it, and two devices that answer with
  the same MAC address are both ignored.
- An entry that already exists follows its device to the address the device
  announces, without a question, and logs in to it there with the login the
  device used before, never with a weaker one.
- When you reconfigure the address of an entry, a device that announces the
  MAC address of another one is refused before your password is sent to it.

An address you type yourself has no such step: check it before you enter your
password. Keep the devices you do not trust on a guest network, away from
Home Assistant.

Details: [sensitive members of an answer](../protocols/discovery.md#sensitive-members),
[how a discovered device is handled](../protocols/discovery.md#entry-points),
[downgrade protection](../protocols/camera-channel.md#downgrade-protection)
and [the search of the cameras a hub lists](../integration/architecture.md#camera-search).

## Encryption and the local network

The control channel of the devices is encrypted, but the devices sign their
own certificate, which cannot be verified. The RTSP streams and the ONVIF
events are not encrypted. Keep the devices on a trusted local network, and
never forward their ports to the internet.

The video streams are read with the camera account. The integration proves with
a digest that it knows its password, which does not cross the network.

The check made as you enter this account is different: Home Assistant opens the
stream itself, and logs in the way the device asks for. The cameras seen so far
ask for a digest as well, but whatever answers in place of the camera could ask
for the password in clear. Check the address of the entry before you enter the
account.

Details: [TLS of the camera channel](../protocols/camera-channel.md#tls),
[TLS of the HTTP transports](../protocols/transports.md#tls),
[RTSP account](../protocols/media.md#account) and
[ONVIF service, port and account](../protocols/events.md#service-port-and-account).

## Local address of the live video

The integration reads the video of a camera itself, and serves it to the
players of Home Assistant at an address of its own, so that none of them
receives the camera account.

- This address only works on the machine that runs Home Assistant. It starts
  with `127.0.0.1`, which nothing on the network reaches.
- It holds a random key, drawn again each time the entry is set up. A program
  of the same machine that does not have it is refused.
- The other integrations of Home Assistant that ask for the address of the
  camera, such as a WebRTC server, receive this one. Whoever has it can watch
  the camera until the entry is set up again, from that machine only.
- The video that crosses the network to your browser is protected as the rest
  of the page: over HTTPS when Home Assistant is opened that way, and always
  encrypted over WebRTC.

The camera account itself is only used by the integration, to read the video,
the detections and the clock, and when Home Assistant checks the account you
enter in the setup form.

Details: [local addresses](../protocols/media.md#local-addresses).

## Logs

Credentials, session keys and stream addresses holding the camera account
are never written to the log, nor shown in error messages, even at debug
level. The stream component of Home Assistant may write the local address of
the live video there, with its key replaced by asterisks.

Details: [logging and redaction of the camera channel](../protocols/camera-channel.md#logging-and-redaction)
and [redaction of secrets](../protocols/requests.md#redaction-of-secrets).

## Doorbell ring listener

Home Assistant listens on UDP port 20005, on every IPv4 interface, while an
entry with a doorbell is loaded. It shares the port with the other programs
of its host that open it the same way, each of which receives every
announcement. Only the address a datagram comes from is
used: datagrams from other addresses than the configured devices are
dropped, and the content of an announcement is never read nor logged. Since
anything on the local network can send a datagram from the address of a
device, a ring is a hint, never a proof that someone is at the door.

Details: [how the integration receives rings](../protocols/events.md#how-the-integration-receives-rings).

## Recordings

Recordings are served by Home Assistant to authenticated users only, through
signed addresses. The converted files are kept in the cache folder of Home
Assistant (`.cache/tapo_kasa` in the configuration folder), which is left out
of backups. Those of an entry are deleted with it, and those of a device when
its memory card is formatted from Home Assistant, whichever entry they were
played from; formatting the card of a hub deletes those of every device paired
with it.

Details: [recording view](../protocols/media.md#recording-view).

## Diagnostics

Diagnostics mask the credentials, the addresses, the identifiers and pairing
codes of the devices, the Matter setup codes of the hubs, the names given to
devices, lenses, presets and messages, the Wi-Fi network, the time zone and
location settings, and the night period of the status LED of a hub, which
follows sunset and sunrise at its place. They never hold the content of the
trigger logs, only how they are read. Of the detections of a camera, they tell
whether they are received, how many messages came, how many requests the camera
turned away, and which kinds of detections it repeats. They also hold the time
and the kind of the last alarm of a camera or a doorbell. Of the live video,
they tell how many readers and sessions it has, the format of its tracks and the
kind of its last trouble, never its address nor its key. Review the file before
you share it.

The diagnostics of a device that fails to start tell why, by the name of the
failure alone: its text, which may hold a name or an address, is left out.

Details: [diagnostics of the integration](../integration/architecture.md#diagnostics).
