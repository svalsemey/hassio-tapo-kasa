# Media: RTSP streams, media session and recordings

This document describes how Tapo cameras, doorbells and camera hubs deliver
video, audio, snapshots and recordings, and how the integration uses each
path. It covers every lensed device of the camera dialect: the C1xx, C2xx,
C3xx, C4xx, C5xx and C6xx cameras (single and dual lens, mains and battery
powered), the D1xx and D2xx doorbells, the TC and TD series, and the H200
family camera hubs with the cameras and doorbells paired with them. Kasa
cameras of the legacy IOT family (KC and EC series) use another protocol and
are out of scope; see [the device catalogue](../devices/README.md).

The control channel that carries the recordings search is described in
[camera-channel.md](camera-channel.md) and [requests.md](requests.md); the
ONVIF service on port 2020, used for detections, in [events.md](events.md).
The device-side settings around recordings (memory card, recording plan) are
in [storage-and-recordings.md](../devices/cameras/storage-and-recordings.md),
and the code organisation in [architecture.md](../integration/architecture.md).

## Overview of the media paths

| Path | Transport and port | Credentials | Served by | Carries |
|---|---|---|---|---|
| RTSP | RTSP over TCP 554 (RTP over TCP or UDP) | Camera account created in the Tapo app | Mains powered cameras and doorbells reached directly | Live video and microphone, high and standard definition, per lens |
| Media session | Plain TCP 8800, HTTP-like multipart, AES-128-CBC payloads | User `admin` with the TP-Link account password | Every camera and doorbell (mains and battery), and camera hubs for their children | Snapshots, recording thumbnails, recording download, playback, live preview, speaker (talk) |
| Recordings search | Control channel, HTTPS 443 | Control login | Devices with the `playback` component and a memory card | Days with recordings, recordings of a day |
| ONVIF | HTTP 2020 | Camera account | Mains powered cameras and doorbells | Detections, clock (see [events.md](events.md)) |

### Which device offers which path

| Device | RTSP | ONVIF | Media session | Recordings search | Integration status |
|---|---|---|---|---|---|
| Mains camera or doorbell reached directly (C100, C200, C210, C220, C520WS, D130…) | Yes | Yes | Yes | Yes, with a memory card | Supported |
| Dual-lens camera (C246D…) | Yes, four paths | Yes | Yes | Yes | Supported |
| Battery camera or doorbell reached directly (C410, C425, C460, D210, D230…) | No | No | Yes, wakes the device | Yes | Supported (stills, recordings, speaker; no live video) |
| Hybrid doorbell (D225, D235, TD25, D260) | On battery, no; wired and always on, yes on a D235 from firmware 1.1.14, and on a D225 and a TD25 according to TP-Link (Unconfirmed: the D260) | No on battery; yes on a D225 on firmware 1.2.2, its mode not known; Unconfirmed on the others when wired and always on (TP-Link states that the D235 supports it, but one on 1.2.3 was found without it) | Yes | Yes | Supported: as a battery device on battery, as a mains device wired and always on |
| Camera or doorbell paired with a camera hub | No | No | Yes, through the hub | Yes, through the hub | Supported (stills, recordings, speaker; no live video) |
| Camera hub (H200 family) | No video of its own | No | Relays for its children | Relays for its children | Supported |

A device is classed as battery powered when it lists the `battery` component,
reports `battery_percent`, or reports `power` as `BATTERY`, unless its
`power` or `power_mode` contains `ALWAYS` (a hybrid doorbell kept awake on
its wiring, `W-ALWAYS-ON` or `wired_always_on`)
(`custom_components/tapo_kasa/client/device.py`, `_battery_powered`). The property
`TapoKasaDeviceInfo.streams` in `custom_components/tapo_kasa/client/models.py`
is true only for a lensed device (camera or doorbell) that is not battery
powered; the camera platform adds the condition that the device is reached
directly, not through a hub (`custom_components/tapo_kasa/camera.py`,
`_streams`).

A D235 wired and always on serves RTSP from firmware 1.1.14 on. TP-Link
states that the D225, the D235 and the TD25 serve RTSP only when they are
hardwired, with the jumper cable installed and the always-on mode enabled. It
also states that the D235 supports ONVIF (profile S), without saying in which
mode, but one on firmware 1.2.3 was found without it. A D225 on firmware 1.2.2
serves ONVIF pull points; the mode it ran in is not known. Unconfirmed:
whether a D260 wired and always on serves RTSP, and whether a D235, a TD25 or
a D260 then serves ONVIF; a diagnostics file of such a doorbell with the
camera account set, and a test of ports 554 and 2020 on it, would confirm it.

## RTSP

### Address and paths

The address is `rtsp://<user>:<password>@<host>:554/<path>`. There is no
RTSPS. The paths are the same on every model:

| Path | Stream | `TapoKasaStream` member | Camera entity key | Enabled by default |
|---|---|---|---|---|
| `stream1` | Main lens, high definition (main stream) | `HD` | `camera` (main entity, `name=None`) | Yes |
| `stream2` | Main lens, standard definition (sub stream) | `SD` | `sd_stream` | No |
| `stream6` | Second lens, high definition | `SECOND_HD` | `second_lens` | Yes |
| `stream7` | Second lens, standard definition | `SECOND_SD` | `second_lens_sd_stream` | No |

The second lens is the fixed (wide) or telephoto lens of a dual-lens camera.
TP-Link gives `stream6` and `stream7` for the telephoto lens, and states that
ONVIF offers the wide lens alone.
A single-lens camera serves only `stream1` and `stream2`. The members live in
`custom_components/tapo_kasa/client/stream.py` (`TapoKasaStream`, `RTSP_PORT`
= 554).

### Account

RTSP takes the camera account the user creates per device in the Tapo app
(Device settings, Advanced settings, Camera account). It is neither the
TP-Link cloud account nor the administrator the control channel logs in as.
A device without a camera account refuses every RTSP session. The user name
is case-sensitive. The same account serves ONVIF. The relay proves it with an
HTTP digest alone, so the password itself never travels. The check of the config
flow is made by the stream component of Home Assistant, whose FFmpeg also answers
a basic challenge, with the password in clear; the cameras seen so far ask for a
digest.

The integration keeps the account in the config entry data as
`CONF_STREAM_USERNAME` and `CONF_STREAM_PASSWORD`
(`custom_components/tapo_kasa/const.py`), and reads it with
`stream_credentials` (`custom_components/tapo_kasa/events.py`), which returns
`None` unless both are set.

### URL encoding of the account

The relay never writes the account in an address. The config flow does, for
the check of a camera account: Home Assistant opens the standard definition
stream at the address it is given. `rtsp_url`
(`custom_components/tapo_kasa/client/stream.py`) percent-encodes the user name
and the password in full (`quote(..., safe='')`): every byte outside letters,
digits and `_.-~` becomes `%XX`, a space becomes `%20`, and `:`, `@` and `/`
cannot break the address. An IPv6 host is written between brackets.

Unconfirmed: some firmware decodes form encoding only, where a space is
`+`. Whether every firmware decodes `%20` the same way would be
confirmed by an RTSP session with a camera account whose password contains a
space, on several firmware versions.

### Codecs and resolutions

| Element | Observed values |
|---|---|
| Video codec | H.264 on most models; H.265 (HEVC) for the main stream of the 4K models such as the C260 and the C560WS, with H.264 for the sub stream (seen on a C260) |
| Main stream resolution | The sensor resolution: 1920x1080 on the 1080p models, 2560x1440 on the 2K models (seen on a C320WS V2 1.6.5), 3840x2160 on the 4K models |
| Sub stream resolution | Reduced resolution. Unconfirmed: the exact size per model (640x360 and 1280x720 are the likely values); an RTSP probe of `stream2` on each model would confirm it |
| Audio | G.711 A-law, 8 kHz mono, in 20 ms bursts that arrive irregularly |
| Times | Right in the RTP packets, wrong in the RTCP reports; see [Timing of the packets](#timing-of-the-packets) |

The stream settings are read on the control channel: `getVideoQualities`
with `{"video":{"name":["main"]}}` gives the settings of the main stream
(`video.main`, including `hdr`), and `getVideoCapability` with
`{"video_capability":{"name":["main","minor"]}}` the resolutions, codecs and
rates the main and sub streams accept (`hdrs` lists whether HDR exists).
The integration reads both (`VIDEO_QUALITIES`, `VIDEO_CAPABILITY` in
`custom_components/tapo_kasa/client/catalog.py`) for its `hdr` switch only;
see [system.md](../devices/cameras/system.md) and
[image-and-light.md](../devices/cameras/image-and-light.md).

The quality of the main stream can be changed on some firmware through the
generic `set` method with `{"video": {"main": {"quality": "5"}}}` (values
`"1"` to `"5"`, listed by `getVideoCapability` as `qualitys`); see
[system.md](../devices/cameras/system.md). RTSP keeps working at the same
resolution afterwards. Unconfirmed: seen on a C320WS V2 on 1.6.5 only;
the same write on other models would confirm it. The integration does not
change the stream quality.

### Timing of the packets

Seen on two C260, whose `stream1` is H.265 in 4K and `stream2` H.264:

- **The RTP times of the pictures are right.** They advance by the time
  between two pictures: 42 ms at 24 pictures a second, 58 ms at 17, the pace
  one of them falls to in low light. A key picture comes every 2 to 3
  seconds.
- **The packets arrive irregularly**, up to 530 ms late. The key pictures,
  of 140 to 350 kB in 4K, are the latest. Dating the pictures by their
  arrival therefore moves them.
- **The sender reports are wrong.** Twice a second, the device sends an RTCP
  report for the pictures and one for the sound, whose clock jumps by 0.3 to
  0.7 seconds from one report to the next. A player that applies them, such
  as FFmpeg, sees the times of the stream jump forwards and backwards.
- **A note may follow the picture it belongs to.** In H.265, a packet that
  holds an SEI unit alone (type 39), with the marker bit set, comes after some
  pictures and carries their time. A player takes it for the beginning of the
  next picture, which so gets the time of the previous one: one picture in
  three is concerned. H.264 has the same with SEI units of type 6, rarely.
- **Two pictures may share one time** at the beginning of a session: the
  second one carries the time of the key picture that opens it.
- **The announced rate is not the real one.** The parameter sets announce 25
  pictures a second whatever the device sends, so a player takes each picture
  for 40 ms long when they are 58 ms apart.

What the integration does about each of them is under
[Times put right](#times-put-right). Unconfirmed: the same facts on other
models. A capture of the first minute of `stream1` and `stream2` of another
camera, packets and RTCP reports included, would confirm them.

### Sessions, limits and transport

- A C200 (firmware 1.3.17 and 1.5.7), a C310 and a C260 serve two viewers of
  `stream1` at a time, whoever they are. `stream2` has a limit of its own (seen
  on a C260 with firmware 1.3.2). A TC70 (V1, firmware 1.1.15) served three in
  all without its memory card, one of `stream1` and two of `stream2`.
  Unconfirmed: the same count on other models; opening streams one by one until
  the refusal would tell.
- TP-Link states that a camera gives up to two streams in high definition and
  two in standard definition at once, generally to three local viewers at most,
  the Tapo app and the RTSP and ONVIF clients together, and that a cloud
  subscription takes one of the high definition streams.
- TP-Link also states that only two of these work together: the cloud storage,
  the local storage (the memory card or a camera hub), and a recorder over RTSP
  or ONVIF. The third one puts an end to the recorder. A TC70 (V1, firmware
  1.1.15) did so as long as its cloud storage was on; once it was off, the
  camera served two recorders and the Tapo app while it recorded on its card.
- The `stream_max_sessions` a device declares in its `module_spec` is not this
  limit: it is `10` on every model read, a C200 that serves two viewers
  included.
- One viewer too many has its login accepted, and is turned down after the
  description of the stream, in one of two ways:
  - `SETUP` is answered `406 Not Acceptable` (C200 with firmware 1.3.17 and
    1.5.7, for the third viewer of `stream1`);
  - the connection is closed without an answer (C310, C260). A C260 paired with
    an H500, which serves two viewers of `stream1` at once, does so when `PLAY`
    is sent. FFmpeg then reports *Operation not permitted*, which has nothing to
    do with the camera account.
- `SETUP` may also be answered `400 Bad Request` right after an accepted login,
  under the `CSeq` of the request before: 4 for the request numbered 5 (C510W,
  firmware 1.2.1, to a program that asked for UDP). The reason is unknown.
- A wrong camera account is answered `401 Unauthorized` at `DESCRIBE` (C310
  with firmware 1.9.2, C500 with firmware 1.3.3). The right one may be as well,
  some time after a start of the device and until the next one: one owner told it
  of a C200 (V3, firmware 1.3.15), another of a C210 (V2, firmware 1.4.7). The
  reason is unknown.
- A device that counted too many wrong logins locks its RTSP service. Every
  request is then answered `RTSP/1.0 400 Server is locked`, without any `CSeq`,
  `OPTIONS` and a request under the right account included (C200, C100). A
  restart of the device ends the lock.
- A device that serves no more viewers must not be called again without a pause:
  ten calls a second kept being refused, while the video of the session being
  served froze. Unconfirmed: that the calls are what froze it.
- A session ends when the client stays silent for longer than the device
  announces with it, 15 seconds on a C260 (`Session: ...;timeout=15`). `OPTIONS`
  keeps it open. `SET_PARAMETER` is not fit for it: a C100 and a C110 answer it
  `400 Bad Request`, under the `CSeq` of the request before.
- A session has no other time limit: TP-Link states none, and two C200 were
  recorded for 12 hours without a break.
- The camera account must be the one of the device; a camera whose `stream2`
  kept answering `400 Bad Request` worked again once the account was created
  anew in the Tapo app.
- RTP travels inside the RTSP connection (TCP) or beside it (UDP). Some
  cameras drop frames over TCP; others lose packets over UDP, which may also
  arrive out of order. The integration only uses TCP.

Unconfirmed: the number of sessions on the other models, and whether a hub that
records a camera takes one of them, a C260 paired with an H500 serving two
viewers of `stream1` all the same. Opening sessions one by one with a plain RTSP
client until the refusal, with and without the hub, would confirm it, and tell
whether a model answers `401 Unauthorized` to one viewer too many.

Unconfirmed: how many wrong logins lock the RTSP service, 10 being told for a
C200, how long the lock lasts, from 5 minutes to 24 hours being told and half an
hour most often, whether a request made meanwhile makes it longer, and which
other models have it. Wrong logins sent one by one, then an `OPTIONS` every ten
minutes on one camera and a single one after an hour on another, would tell.

### Devices without RTSP

Battery cameras and doorbells sleep between detections and never open port
554, even when they list a `video` component. Cameras and doorbells paired
with a camera hub are reached through the hub and have no RTSP either. Their
live video only exists through the media session (`preview`, see below).

### How the integration uses RTSP

A device has few sessions to give, while Home Assistant opens a camera
several times at once: a page asks for WebRTC and for HLS together, and the
recordings, the stills and other integrations read the stream as well. The
integration therefore puts a relay between the two (`TapoKasaRelay`,
`custom_components/tapo_kasa/client/rtsp_relay.py`). The relay holds one
session with the device per stream, whatever the number of its readers, puts
the times of the pictures right, and serves the stream again on the machine of
Home Assistant.

```text
device ── one RTSP session per stream ──► relay ──┬─ live ─────► WebRTC provider, other integrations
          (TCP 554, camera account)               └─ segments ─► stream component: HLS, recordings, stills
```

The relay copies the video and the sound as they are: nothing is decoded nor
encoded again.

#### Local addresses

```text
rtsp://127.0.0.1:<port>/live/<stream>?auth=<key>
rtsp://127.0.0.1:<port>/segments/<stream>?auth=<key>
```

- `<port>` is a free port the system gives when the entry is set up. The relay
  listens on 127.0.0.1 only, so nothing outside the machine reaches it.
  Opening it does not call the device.
- `<stream>` is the path of the stream on the device, such as `stream1`.
- `<key>` is made of 24 random bytes (`secrets.token_urlsafe`), new at each
  setup of the entry. Its name is `auth` because Home Assistant hides the
  value of a query of that name in its log. A wrong key and an unknown stream
  are both answered `404 Not Found`.
- The camera account stays in the client package: no address given to a
  player holds it.

The address tells the relay what its reader needs. The software name a reader
announces would not: two readers of different needs are often built on the
same library.

| | `live` | `segments` |
|---|---|---|
| Given by | `stream_source` | `async_create_stream` |
| Read by | The WebRTC provider of Home Assistant, and any integration that asks for the source of the stream | The stream component: HLS, `camera.record`, stills of the stream |
| Tracks | Pictures and sound | Pictures only: the stream component plays AAC and MP3 alone, and leaves G.711 out |
| On opening | The latest group, that is the latest key picture and what follows it, with its times brought 100 times closer together, 50 kB every 10 ms | The [lead-in](#lead-in), when one is due, then the latest group at its own times |
| Key pictures | At the time the device gave | At most 10 ms after the picture before |
| While the device sends nothing | An empty RTCP report every 2 seconds, so that the reader waits | Nothing: the stream component gives up by itself after 5 to 10 seconds, and the camera becomes unavailable. It reads again after 10 seconds, then 20, 30 and so on, 10 more after each try, until the stream has played for 5 minutes |

A `live` reader so shows the present at once: it runs through the pictures
since the latest key picture in a few hundredths of a second, instead of
staying behind by as much. The sound begins with the first picture, since a
player counts the time of each track from its first packet, and is not held
back by the pictures still to be sent.

A reader receives RTP inside its RTSP connection. One that asks for UDP is
answered `461 Unsupported Transport`, and goes on with TCP as the usual
players do.

#### Session with the device

| Step | Rule |
|---|---|
| Opening | When a reader asks for the description of a stream. 8 seconds at most for the whole opening |
| Login | HTTP digest under the camera account, with SHA-256 when the device offers it and MD5 otherwise |
| Keeping it open | `OPTIONS` at half the time the device announces, less one second: every 6.5 seconds for 15 seconds. The answer is waited for 5 seconds |
| End | 10 seconds after the last reader left, so that a page opened again finds the stream playing. `TEARDOWN` is sent at every end the device did not make, which frees its place at once |
| Another try | 1, 2, 4, then every 5 seconds, only while somebody reads |
| Refused camera account | The readers are hung up on, and the device is not called again for 1 minute, then 5, then every 15, since each wrong login counts |
| Locked device | The readers are hung up on, and the device is not called again for 5 minutes, then 10, 20, then every 40: longer than most locks are told to last, in case each request prolongs them |

The two long pauses belong to a stream and hold whoever asks for it. The pause
of a lock also holds whoever asks for another stream of the device, unless that
stream is under way: two streams asked for by turns would otherwise leave the
device alone for less time than either of them does. The pauses are counted for
each stream, those of an account, those of a lock and the short ones apart, and
start from the first again once pictures have come. Two things end a long pause
early:

- the device answers the control channel again after a refresh it missed, as
  after a restart, which ends a lock. A failure that follows is given the next
  pause, not the first one;
- the entry is set up again, by a reload or by **Reconfigure**, which a
  corrected camera account goes through: its relay is a new one, and knows
  nothing of the failures.

An answer is taken for the request under way when it repeats its `CSeq`. An
error, whose status is 400 or more, is taken whatever its `CSeq` and without
one: the requests go one at a time, and one left without an answer ends the
session, so an error cannot be about another one. An error that comes while
nothing is asked is dropped.

The description of the stream is remembered from one session to the next, and
the numbers and the times of the packets go on: a reader sees a pause, not
another stream. When a session is opened again, a reader is hung up on only if
the device then describes its stream otherwise.

A reader that asks for a description the relay does not have yet waits 4
seconds at most, then gets `503 Service Unavailable`, or `401 Unauthorized`
for a refused camera account. It gets them at once during a long pause. Once it
has the description, it is never sent an error: it waits for the device or is
hung up on.

#### Times put right

Each packet is renumbered and dated before it is served
(`custom_components/tapo_kasa/client/rtp.py`), against the defects listed under
[Timing of the packets](#timing-of-the-packets):

| Correction | Why |
|---|---|
| The RTCP reports of the device are dropped | Their clock jumps. The stream component drops every picture whose time does not grow, about a third of them when these reports are applied |
| A packet that holds only notes (SEI units, delimiters or filler, which a decoder does without) is dropped between two pictures, and kept inside one, as between the parameter sets and the picture they belong to | It would give its time to the next picture, which would be dropped in turn. A packet of parameter sets does not finish a picture, whatever its marker bit |
| The sequence numbers are written anew | Without a hole where a packet was dropped, which a reader would take for a loss |
| The time of each picture is at least 10 ms after the one before, and the delay is given back at the next picture | Two pictures of the same time cannot be put in order |
| The times of the device are trusted, except a jump backwards or of more than 5 seconds, and those of a new session: the stream then goes on from its latest time, by the time that passed meanwhile, 3.3 hours at most (a quarter of what the 32 bits of a time can tell, beyond which a reader could take the step for one backwards) | A device that sets its clock would otherwise stop its video, and each session starts from a time of its own |
| On `segments`, each key picture is dated 10 ms after the picture before it, 10 seconds early at most, and the next picture is back at its own time | Home Assistant ends a segment at the time of the next key picture, but the last picture of the segment lasts what the announced rate says. When the device films more slowly than it announces, the segment ends before the time told, by 18 ms at 17 pictures a second. The player waits for these missing milliseconds and loads the same part again and again, on a black screen |

The time of arrival of the packets is never used, and
`use_wallclock_as_timestamps` stays off: dates taken at the arrival grow, but
their irregularity makes the same gap at the end of the segments.

#### Lead-in

The stream component answers the player only once it holds a whole segment and
the first part of the next one. A segment lasts 5.9 seconds at least and ends
at a key picture: a stream just opened would show nothing for 7 to 10 seconds.

A reader of `segments` is therefore first given copies of the latest key
picture, dated in the seconds before it (`lead_in` in `client/rtp.py`). They
make the segment the stream component waits for. The player, which starts two
seconds before the end of what it is given, shows this picture for a moment,
then the live video. On a C260, the picture is there 0.3 to 0.9 seconds after
the click, and the video runs about two seconds behind the camera.

With the default shortest segment of 5.9 seconds, the copies are dated, in
seconds from the second one:

```text
-0.04   0   0.95   1.9   2.85   3.8   4.75   5.7   5.8   5.82   5.84   5.86   5.88   5.9   6.85   7.8
```

and the key picture itself at 8.75. In general, for a shortest segment of
`wait` seconds:

| Dates | Reason |
|---|---|
| One copy 0.04 second before the others | Home Assistant dates the first picture it reads again, just before the second one, by the duration announced for a picture. The first copy takes this in, so that the others keep their dates |
| One every 0.95 second up to `wait` - 0.1 | A part of a segment lasts one second at most, and has to hold a picture |
| One every 0.02 second from there to `wait` | Home Assistant ends the segment at the first key picture that comes `wait` after its first one, whose date is only known within a tenth of a second. The copy before that end must be closer to it than the duration of a picture: otherwise the segment ends on a hole, and the player loads it again without end |
| Two more, 0.95 second apart, then the key picture 0.95 second after them | They keep the end of the segment out of the last two seconds, where the player starts |

- The copies are sent in one write with the group that follows: about 16 times
  the key picture, or 2 to 6 MB in 4K, on a connection that does not leave the
  machine.
- Their sequence numbers run backwards from the first packet of the key
  picture, so that nothing is missing between them and the live video.
- A reader that opens before a whole key picture is there waits for it, and
  then gets the lead-in and the group. A key picture is whole when the first
  packet of the next picture arrives.
- There is no lead-in for a recording that starts on a stream nobody watches:
  the file would begin with nine seconds of a still picture. A recording that
  starts while somebody watches joins the stream under way: Home Assistant waits
  for the end of the segment being made, which the file begins with, after the
  ones before it that a `lookback` asks for. In the first seconds of a view, that
  segment begins with the end of the lead-in, and the one before holds the rest:
  the file begins with about three seconds of a still picture, or about nine with
  a `lookback` of six seconds or more.
- There is none either while the stream component still holds segments, as
  after a cut: the player has something to show already.
- Nor is there one when the shortest segment is under 3 seconds, as with
  `ll_hls: false` in the configuration of the stream component (1.9 seconds):
  the end of the segment would fall in the seconds the player starts from.
- A key picture so heavy that its copies would exceed 16 MB gets none: the
  player then waits for the device.

#### Errors of the live video

| What happens | Error of the client | Readers | What the user is told |
|---|---|---|---|
| The device closes the connection, or refuses with any status, at `SETUP` or `PLAY`, once it has taken the login for the description | `TapoKasaStreamBusyError` | Wait | `stream_busy` |
| The camera account is refused (`401` or `403`) when the description is asked for | `TapoKasaAuthError` | Hung up on | `camera_account_refused` |
| A request is refused, at any step or while the video plays, by an error whose first line holds the word *locked*, in any case and whatever the status | `TapoKasaStreamLockedError` | Hung up on | `stream_locked` |
| The session is open, but no picture comes for 5 seconds; the sound does not count | `TapoKasaNoPictureError` | Wait | `stream_no_picture` |
| The connection is refused, cut or too slow | `TapoKasaConnectionError` and its subclasses | Wait | `cannot_connect` |
| The description is refused for another reason, or holds no picture in H.264 or H.265 | `TapoKasaResponseError` | Wait | `invalid_response` |
| Another device answers at the address of the entry | none: the camera withdraws its stream | Hung up on | `unexpected_device` |
| The local port cannot be opened | `OSError` | none | `live_video_unavailable`: the setup of the entry fails, and Home Assistant tries it again |

The user is told in two ways: a request for a still that fails gives the text
of the trouble the stream is in, and a warning is written in the log. One
failure that the next try repairs is not worth a warning: a trouble is told at
the second failure in a row, or at once for a refused camera account and for a
locked device. Each kind of trouble is a warning the first time in a setup of
the entry and a debug line after that, and the return of the video is told at
info level when a warning was. While privacy mode is on, a stream without a
picture is only told at debug level; a failure that follows once it is off is a
warning.
Privacy mode is the one of the latest refresh, up to 30 seconds old: a lens
masked from the Tapo app may be warned of.

What the streams become while the lens is masked depends on the model and on
its firmware (see
[privacy mode](../devices/cameras/image-and-light.md#privacy-mode)):

| Device | RTSP streams in privacy mode |
|---|---|
| C260; C216 (hardware 1.0, firmware 1.3.2) | Go on, with black pictures |
| C200 (hardware 1.0, firmware 1.0.14); C225 (hardware 1.0, and hardware 2.0 from firmware 1.0.11) | Go on, with a still picture that tells of privacy mode |
| C110 | Go on, both the picture and the sound track, at about 106 kbit/s instead of 1200 (Unconfirmed: what they then hold) |
| C225 (hardware 2.0, firmware 1.0.7) | Stop |

Unconfirmed: the other models; the log of one watched as privacy mode is
switched on would tell.

#### Limits of the relay

| Limit | Value | Beyond it |
|---|---|---|
| Memory taken by the group kept for the next reader, 200 bytes for each packet beside its content | 16 MB | The group is forgotten, and new readers wait for the next key picture |
| Data waiting for a slow reader, the pictures a `live` one is still to be sent at its opening included, with 200 bytes for each of their packets | 32 MB | The reader is hung up on, and comes back on a key picture |
| Time from the connection of a reader to its `PLAY` | 20 s | The connection is closed |
| Connections at once that have not shown the key | 32 | The oldest one is closed |
| Bytes a connection sends before it shows the key | 8 kB | The connection is closed |
| Head of an RTSP message | 16 kB | The connection is closed |
| Body of an RTSP message | 64 kB | The connection is closed |
| Tracks of a stream | 8 | The description of the device is refused |

Only the latest group of each stream being read is kept. Of the description of
the device, a reader is only given the codecs and their parameters.

#### Cameras

`custom_components/tapo_kasa/camera.py`, `TapoKasaCamera`
(`PARALLEL_UPDATES` = 1):

- An entry that holds a camera account uses `_ACCOUNT_CAMERAS`: the four
  streaming cameras of the table of [paths](#address-and-paths), created for a
  mains device reached directly (`_streams`, `_streams_second_lens`), plus
  `_STILL_CAMERA` (key `camera`, stills only) for a lensed device that serves
  no stream. An entry without a camera account uses `_CAMERAS`: the still-only
  camera for every lensed device.
- `stream_source` returns the `live` address, and `async_create_stream` gives
  the `segments` one to the stream component. Neither calls the device.
- The frontend offers WebRTC, with the sound and hardly any delay, when the
  browser plays the codec and reaches the WebRTC provider of Home Assistant.
  It plays HLS otherwise, without the sound. H.265 over WebRTC needs Chrome 136
  or Safari 18 at least; Firefox plays only H.264 that way.
- The WebRTC provider reads a local address: one that runs on another machine
  than Home Assistant cannot reach it, and the live video is then played over
  HLS.
- An integration that asks Home Assistant for the source of the stream gets
  the `live` address, and so takes no session of its own.
- While another device answers at the address of the entry, a camera has no
  live video: `stream_source` returns `None`, the feature `STREAM` is
  withdrawn, and a stream under way is stopped and forgotten
  (`_async_drop_stream`), with the pictures it holds. The live video comes
  back once the device itself answers.
- A stream ends with its entity as well, when the entry is reloaded, unloaded
  or deleted. The relay then ends the session with the device, hangs up on
  every reader (`hang_up`) and refuses the stream until a camera gives its
  address again, so that a player that calls again never reaches the device.
  The stream ends even when the preferences of the camera have Home Assistant
  preload it, which then plays it again at its next start, unless somebody
  watches it before. A recording under way is cut short and written with what
  it holds, unless it holds nothing yet, as in its first seconds.
- `stream_options` hold the RTSP transport of the stream component alone,
  `tcp`.
- Supported features: `CameraEntityFeature.STREAM` for the streaming
  cameras, and `ON_OFF` when the privacy mode setting is reported (on means
  the lens is not masked).
- The files of `camera.record` have no sound, for the reason HLS has none.
- The removal of a camera waits for the end of its stream for five seconds
  at most (`_STREAM_END_WAIT`). A stream ends at its next packet, which a
  silent device holds back: the relay then hangs up on it.

Status: live video over RTSP is **Implemented** for mains cameras and
doorbells reached directly. Live video for battery devices and hub children
is **Not implemented** (it would need the media session `preview`).

## Media session on TCP 8800

The media service runs on TCP port 8800 (`MEDIA_PORT` in
`custom_components/tapo_kasa/client/const.py`) of every camera, doorbell and
camera hub. It is plain TCP without TLS; the payloads are encrypted with
AES-128-CBC under a key derived from the account password. One TCP
connection carries one login and then a sequence of multipart parts in both
directions. The client is `TapoKasaMediaSession` in
`custom_components/tapo_kasa/client/media.py`.

### Opening the connection

The client writes an HTTP/1.1 request head and no body:

```http
POST /stream HTTP/1.1
Content-Type: multipart/mixed;boundary=--client-stream-boundary--
Connection: keep-alive
Content-Length: -1

```

- The path is always `/stream`.
- `Content-Length: -1` announces an unbounded body: the multipart parts
  follow on the same connection for as long as it stays open.
- For a camera or doorbell paired with a camera hub, the request goes to the
  hub and the request line carries a query, and the head an extra header
  (see [Hub children](#hub-children)).

### Login: HTTP digest with a hashed password

**Round 1.** The device answers the head with a challenge:

```http
HTTP/1.1 401 Unauthorized
WWW-Authenticate: Digest realm="TP-LINK IP-Camera", qop="auth", nonce="a1b2c3d4e5f60718a1b2c3d4e5f60718", opaque="64943214654649846565646421", encrypt_type="3"

```

| Parameter | Meaning |
|---|---|
| `realm` | `TP-LINK IP-Camera` on most devices, `TP-Link IP-Camera` on a C500 on 1.3.5; a client echoes it as received (`_authorization` does) |
| `algorithm` | `MD5` on cameras (a C500 on 1.3.5 names it); `SHA-256` on a camera hub that serves the request shape of [Recordings stored on a camera hub](#recordings-stored-on-a-camera-hub) (an H200 on 1.7.5). The integration does not read it and always answers with MD5 |
| `qop` | `auth` |
| `nonce` | 32 hexadecimal characters, new per connection |
| `opaque` | Echoed back when present |
| `encrypt_type` | `3` announces that the secret is the SHA-256 form of the password; absent otherwise |

The status lines are not always HTTP/1.1: a C500 on 1.3.5 answers
`HTTP/1.0 401 Unauthorized`, with a `Server: Streamd` header. Some firmware
sends a body `HTTP ERROR 401` after the head without announcing it with
`Content-Length`; those bytes then precede the next status line. The
integration's `_status` skips everything before `HTTP/` when it reads a
status line, and accepts any HTTP version there.

**Hashed password.** The secret is a hash of the **TP-Link account
password** (the cloud account the device is bound to), written in upper-case
hexadecimal:

| Challenge | Secret |
|---|---|
| `encrypt_type="3"` | `upper(hex(SHA-256(password)))`, 64 characters |
| no `encrypt_type` | `upper(hex(MD5(password)))`, 32 characters |

The media port always takes the account password, whatever user and password
the control channel was given; the user name of the digest is always
`admin` (`_USERNAME`).

Some firmware (a C410 on 1.3.5) announces `encrypt_type="3"` yet only accepts
the MD5 form. A refused secret cannot be retried on the same connection, so
the integration (`_async_connect`, `_async_login`) tries the SHA-256 form,
and after a `401` opens a new connection and answers its new challenge with
the MD5 form. The last refusal raises `TapoKasaAuthError`.

**Round 2.** The client sends the same head again on the same connection,
with an `Authorization` header computed as in RFC 2617 with `qop=auth`:

```text
HA1      = MD5("admin:" realm ":" secret)            lower-case hex
HA2      = MD5("POST:/stream")                       lower-case hex
response = MD5(HA1 ":" nonce ":00000001:" cnonce ":auth:" HA2)
```

```http
Authorization: Digest username="admin",realm="TP-LINK IP-Camera",uri="/stream",algorithm=MD5,nonce="a1b2c3d4e5f60718a1b2c3d4e5f60718",nc=00000001,cnonce="<48 hexadecimal characters>",qop=auth,response="<32 hexadecimal characters>",opaque="64943214654649846565646421"
```

- `uri` is `/stream`, without the query a hub child's request line
  carries; `HA2` covers the same text. The newer request shape of camera
  hubs differs: its challenge names `algorithm="SHA-256"` and its `uri`
  covers the query (see
  [Recordings stored on a camera hub](#recordings-stored-on-a-camera-hub)).
- `nc` is always `00000001`: each connection logs in once.
- The integration draws `cnonce` as 24 random bytes in hexadecimal
  (`token_hex(24)`).
- `opaque` is appended only when the challenge had one.
- A challenge value that is not printable ASCII is refused
  (`digest_challenge` in `client/challenge.py`), as it would be written back
  into the header.

**Acceptance.** The device answers:

```http
HTTP/1.1 200 OK
Content-Type: multipart/mixed;boundary=--device-stream-boundary--
Key-Exchange: username="admin" nonce="c0ffee00c0ffee00c0ffee00c0ffee00"

```

| Header | Content |
|---|---|
| `Key-Exchange` | Mandatory. `username` is the account name used to derive the vector; `nonce` (32 hexadecimal characters) is the key nonce, different from the digest nonce |
| `Content-Type` | Names the boundary of the device's parts; `--device-stream-boundary--` when absent |

| Answer to round 2 | Meaning | Integration |
|---|---|---|
| `200` with `Key-Exchange` | Logged in | Connection kept |
| `401` | Secret refused | Next password form on a new connection, `TapoKasaAuthError` after the last |
| Any other status, or `200` without a usable `Key-Exchange` | Unexpected | `TapoKasaResponseError` |
| Round 1 answered `200` without a challenge | Seen on a C101 on 1.5.7 provisioned without a cloud account | `TapoKasaResponseError` (not handled) |

Unconfirmed: the C101 case was seen on one device only. Whether such a device
then sends unencrypted parts, and how a client should log in to it, would be
confirmed by a capture of a device set up without a cloud account.

### Payload encryption

Once logged in, both sides derive:

```text
key = MD5(key_nonce ":" secret)        16 raw bytes
iv  = MD5(username ":" key_nonce)      16 raw bytes
```

`secret` is the hashed password form the login accepted, `key_nonce` and
`username` come from `Key-Exchange` (`_media_cipher`, `_key_exchange`). The
body of every part marked `X-If-Encrypt: 1` is AES-128-CBC with PKCS#7
padding, each body encrypted on its own with the same key and the same
vector (the chaining restarts at every part). The integration decrypts with
`aes_cbc_decrypt` (`custom_components/tapo_kasa/client/crypto.py`):

- a body that is empty or whose length is not a multiple of 16 raises
  `TapoKasaResponseError`;
- a padding that does not check out means the key is wrong, that is, the
  password does not match: `TapoKasaAuthError`.

**Encryption with a device secret.** A `Key-Exchange` with
`username="none"` announces media encrypted with a fixed secret of the
firmware instead of the password. The firmware secret is the text
`TPL075526460603`: `key = MD5(key_nonce ":TPL075526460603")` and
`iv = MD5("none:" key_nonce)`. The integration derives this key:
`_key_exchange` in `custom_components/tapo_kasa/client/media.py` takes the
secret `FIRMWARE_SECRET` (`client/const.py`) in place of the hashed password
when the key exchange names the account `none` (`_NO_ACCOUNT`), and the
hashed password accepted at login for any other account; the key and the
vector come from `_media_cipher` either way. A padding that does not check
out raises `TapoKasaAuthError` with either secret. Status: **Implemented**.

Unconfirmed: which firmware and settings make a device announce `none`; a
capture of such a key exchange would tell.

### Multipart framing

After the login, the connection carries parts. A part is a delimiter line, a
head of header lines, an empty line, then a body whose exact length the
`Content-Length` header gives.

**Parts sent by the client** (`_part`). The delimiter is `--` followed by the
client boundary, that is `----client-stream-boundary--`. Lines end with CRLF.

| Part | Headers, in order | Body | Trailing CRLF after the body |
|---|---|---|---|
| Request | `Content-Type: application/json`, `Content-Length`, `X-Data-Window-Size` | Compact JSON request | Yes |
| Speaker audio | `Content-Type: audio/mp2t`, `X-If-Encrypt: 0`, `X-Session-Id`, `Content-Length` | MPEG-TS packets, unencrypted | No |
| Acknowledgement | `X-Session-Id`, `X-Data-Received`, `Content-Length` | `{"type":"notification","params":{"event_type":"stream_sequence"}}` | No |

Example of a request part (CRLF line ends, the body on one line):

```text
----client-stream-boundary--
Content-Type: application/json
Content-Length: 189
X-Data-Window-Size: 50

{"type":"request","seq":1001,"params":{"download":{"client_id":5,"channels":[0],"media_type":3,"start_time":"1767225600","player_id":"0f1e2d3c-4b5a-4968-8776-655443322110"},"method":"get"}}
```

An acknowledgement part is, byte for byte (CRLF line ends, no CRLF after the
body, `7` being the stream id and `50` the sequence acknowledged):

```text
----client-stream-boundary--
X-Session-Id: 7
X-Data-Received: 50
Content-Length: 65

{"type":"notification","params":{"event_type":"stream_sequence"}}
```

**Parts sent by the device.** The device writes a delimiter line, `--`
followed by its boundary, then a head ended by an empty line, then the body:

| Header | Values | Meaning |
|---|---|---|
| `Content-Type` | `application/json`, `video/mp2t`, `image/jpeg` | Kind of body |
| `Content-Length` | Decimal | Exact length of the body |
| `X-If-Encrypt` | `0` or `1` | Whether the body is encrypted |
| `X-Session-Id` | Text or number | Stream the part belongs to; may be absent on JSON parts, whose `params.session_id` then names it |
| `X-Data-Sequence` | Decimal | Sequence number of a data part, used for acknowledgements |

The integration (`_async_read`) skips whatever precedes the boundary,
reads the head up to the empty line, reads exactly `Content-Length` bytes,
decrypts when `X-If-Encrypt` is `1`, and parses a JSON body. The stream id is
taken from `params.session_id` of a JSON body first, then from
`X-Session-Id`.

The device's delimiter line is the boundary prefixed with `--`, that is
`----device-stream-boundary--`, as for the parts of the client. The
integration searches for the boundary text inside the line, which matches
it.

### Requests, responses and notifications

A request is a JSON object written without spaces:

```json
{"type":"request","seq":1001,"params":{"<method>":{...},"method":"get"}}
```

- `<method>` names the operation: `download`, `playback`, `preview` or
  `talk`. `params.method` is always `"get"`.
- `seq` is chosen by the client and repeated in the response, which routes
  it. The integration starts at a random value in 1000–32767 and increments
  it, wrapping inside that range (`_FIRST_SEQ`, `_SEQ_SPAN`).
- `X-Data-Window-Size` of the request part sets the acknowledgement window
  of the stream it opens.

The device answers with a JSON part:

```json
{"type":"response","seq":1001,"params":{"error_code":0,"session_id":"7"}}
```

A refusal carries a non-zero `params.error_code` (or, on some firmware, a
top-level `error_code`); the integration raises `TapoKasaDeviceError` with
that code (`_check`). A response without a stream id raises
`TapoKasaResponseError`. Parts that arrive before the response, for example
the tail of an earlier stream, are skipped.

The data of the stream follows as parts tagged with the stream id. A finite
stream (snapshot, thumbnail, download) ends with a notification, which may
carry no stream id:

```json
{"type":"notification","params":{"event_type":"stream_status","status":"finished"}}
```

**Acknowledgements.** The device numbers its data parts in
`X-Data-Sequence`. When a sequence number is a multiple of the window
(`0` included), the client sends an acknowledgement part with
`X-Data-Received: <sequence>`. Unconfirmed: that a device stops sending
once a whole window is left unacknowledged; a download run without
acknowledgements would confirm it.

**Codes.**

| Code | Meaning | Integration |
|---|---|---|
| `-52405` | Too many requests: one download or one live view more than the device serves (see [Keep-alive, closing and concurrency](#keep-alive-closing-and-concurrency)) | Busy: always raised, also for a thumbnail |
| `-52407` | Too many clients on the media port | Busy, as above |
| `-52417` | Playback session occupied | Busy, as above |
| `-52435` | Playback sessions full | Busy, as above |
| any other | Refused request (a thumbnail that does not exist, an invalid time) | Raised, except for a thumbnail, which gives no image |

The busy codes are `MEDIA_BUSY_CODES` in
`custom_components/tapo_kasa/client/const.py`. A refused password is never
taken as a refusal of an image: it is raised for a thumbnail as well. The
speaker media player turns a busy code into the translated error
`media_player_busy` (a device that cannot serve the speaker next to its
other streams).

### Channels

A connection is bound to the media type of its first request: a later
request of another media type on the same connection is not served. The integration
keeps one `_Channel` per kind of stream and opens a new connection when the
kind changes (`_async_link`).

| Channel (`_Channel`) | Request member | Hub child `type` | Window | Ends with `finished` |
|---|---|---|---|---|
| `_SNAPSHOT` | `download`, `media_type` 3 | `sdvod` | 50 | Yes |
| `_THUMBNAIL` | `download`, `media_type` 2 | `download`, then `sdvod` | 50 | Yes |
| `_DOWNLOAD` | `download`, `media_type` 0 | `download`, then `sdvod` | 200 | Yes |
| `_LIVE` | `preview` | `video` | 50 | No |
| `_TALK` | `talk` | `video` | 500 | No |

The windows are those the Tapo app uses.

The `client_id` of the `download` requests is the playback client
identifier the control channel gives (`getUserID`, see
[Recordings search](#recordings-search)); `player_id` is a random UUID the
integration draws once per session (`TapoKasaMediaSession._player`).

### Snapshot

```json
{"type":"request","seq":1002,"params":{"download":{"client_id":5,"channels":[0],"media_type":3,"start_time":"1767225600","player_id":"0f1e2d3c-4b5a-4968-8776-655443322110"},"method":"get"}}
```

| Member | JSON type | Value |
|---|---|---|
| `client_id` | integer | Playback client identifier from `getUserID` |
| `channels` | array of integers | `[0]`: the main lens |
| `media_type` | integer | `3`: live snapshot |
| `start_time` | string | Current Unix time in seconds; the device ignores it |
| `player_id` | string | Client identity, a UUID |

The device answers with a response, one `image/jpeg` part (encrypted or not
as `X-If-Encrypt` says), then `finished`. The image is 640x360 whatever the
streams are set to (seen on a C246D and a C510W), and takes about 0.1 to
0.2 s on a mains camera. A battery device wakes up for it, which takes
longer and costs battery.

Integration: `TapoKasaMediaSession.async_snapshot(user_id=...)` returns the
last JPEG received before `finished`; no image raises
`TapoKasaResponseError`. Status: **Implemented** (camera stills, see
[Camera stills](#camera-stills)).

Unconfirmed: whether `channels` `[1]` gives a still of the second lens of a
dual-lens camera. The integration always asks `[0]` and lets the second-lens
cameras take their stills from their RTSP stream.

Unconfirmed: a C200 on 1.3.17 does not answer the snapshot request within
4 s, while a picture of its RTSP stream comes in about 0.3 s; repeated
snapshot requests to such a device would confirm it.

### Recording thumbnail

```json
{"download":{"client_id":5,"channels":[0],"media_type":2,"start_time":"1797681600","player_id":"0f1e2d3c-4b5a-4968-8776-655443322110"},"method":"get"}
```

`media_type` 2 with `start_time` set to the start of a recording, as the
recordings search lists it (a string of Unix seconds). The device keeps an
image (640x360, about 0.2 s) for **detection recordings only**. For a
continuous recording (`video_type` 1) the device accepts the request and
then stays silent until the client gives up.

Integration: `async_thumbnail(start, user_id=...)` returns the JPEG, or
`None` when the device stays silent for the time limit or refuses the
request for a reason other than being busy; a busy code and a refused
password are raised. The recording view only asks for a thumbnail when
`has_thumbnail` is true (`video_type` known and not 1). Status:
**Implemented**.

### Recording download

```json
{"download":{"client_id":5,"channels":[0],"media_type":0,"start_time":"1797681600","end_time":"1797681671","player_id":"0f1e2d3c-4b5a-4968-8776-655443322110"},"method":"get"}
```

| Member | JSON type | Value |
|---|---|---|
| `media_type` | integer | `0`: recording |
| `start_time`, `end_time` | string | Unix seconds of the recording, exactly as the search listed them |

The device sends the recording as encrypted `video/mp2t` parts as fast as
the network allows (a 71 s clip arrived in about 9 s), then `finished`. It
only sends recordings of the day that was searched last on the control
channel: a download of a recording whose day was not searched just before
sends nothing. A device lists a recording before it has closed it, so the
last recording of the day may still be growing; the integration refuses to
download a recording that ended less than 60 s ago (`_RECORDING_MARGIN`).

Integration: `async_download(start, end, user_id=...)` yields the decrypted
transport stream payloads until `finished`; leaving the iterator early
aborts the connection, which the device would otherwise keep filling. The
recording view searches the day right before every download. Status:
**Implemented**.

Some devices do not serve `download`:

- An H200 hub (firmware 1.7.7) accepts `download` for a paired camera on a
  connection opened with `type=sdvod`, but never sends data there, while
  `playback` works. On a connection opened with `type=download` it sends the
  recording (see [Hub children](#hub-children)).
- A C100 V2 on 1.3.17 accepts both and never sends data (its recordings are
  only reachable through the vendor's peer-to-peer service).

### Playback (real time)

```json
{"playback":{"client_id":5,"channels":[0,1],"scale":"1/1","start_time":"1797681600","end_time":"1797681671","event_type":[1,2]},"method":"get"}
```

| Member | JSON type | Value |
|---|---|---|
| `channels` | array of integers | `[0, 1]`: both lenses where present |
| `scale` | string | `"1/1"`: real time |
| `start_time`, `end_time` | string | Unix seconds |
| `event_type` | array of integers | Recording types to include (1 continuous, 2 motion) |

`playback` streams the recording in real time and does not stop at
`end_time`: it goes on with the following recordings until the client
closes the connection, so a client cuts it by measuring the duration it
received. A hub serves it on a connection opened with `type=sdvod`: seen for a
C420 on an H200 on 1.2.18 and for a D230 on an H200 on 1.7.7. Status: **Not
implemented**; the integration only uses `download`.

### Live preview

```json
{"preview":{"audio":["default"],"channels":[0],"resolutions":["HD"]},"method":"get"}
```

| Member | JSON type | Value |
|---|---|---|
| `audio` | array of strings | `["default"]`: include the microphone |
| `channels` | array of integers | `[0]` |
| `resolutions` | array of strings | `["HD"]` or `["VGA"]` |

The device streams encrypted `video/mp2t` parts without end. Each lens of a
dual-lens camera comes as its own video stream inside the same transport
stream, next to the microphone audio, except on a C840 (see below). This is the
only live video of battery devices and of cameras paired with a hub.

The codecs depend on the model. Those below were read on this service, and say
nothing of the RTSP streams:

| Model | Firmware | `HD` | `VGA` | Sound |
|---|---|---|---|---|
| C325WB | 1.4.4 | H.264 | H.264 | G.711 A-law |
| C225 | 1.3.2 | H.264 | H.264 | G.711 A-law |
| D235 | 1.2.2 | H.265, 2560x1920 | H.264 | Opus |
| C840 | 1.4.5 | H.265 | H.264 | AAC, announced by a second program map table about 60 ms after the first |

- The 4K models send H.265 in `HD` as well.
- On a C840 on 1.4.5, a connection carries one lens, which changes from one
  connection to the next whatever `channels` asks for (`0`, `1` or `2`).
- A C225 on 1.3.2 in privacy mode accepts the live view and sends nothing,
  while its RTSP streams go on. A client needs a time limit of its own.

Unconfirmed: a battery C425 on 1.2.4 streams 2560x1440 for `HD` and 1280x720
for `VGA`, both H.264 next to 8 kHz A-law audio, and wakes up for it; a
capture of both resolutions would confirm it.

Integration: `async_live(hd=True)` builds the request and yields the
decrypted payloads, but nothing calls it. Status: **Not implemented** in
entities (live view of battery devices and hub children is missing).

### Talk (two-way audio, speaker)

```json
{"talk":{"mode":"aec"},"method":"get"}
```

`mode` `aec` asks for full-duplex talk with acoustic echo cancellation.
Unconfirmed: the other modes the firmware accepts (a half-duplex mode is
likely); a capture of the Tapo app switching its talk mode would confirm
them.

After the response, the client sends speaker parts (`audio/mp2t`,
`X-If-Encrypt: 0`, the stream id): first one part with the program
association table and the program map table, then parts of 8 kHz mono
G.711 A-law in packetised elementary streams (see
[The speaker stream](#the-speaker-stream)). The device plays what it
receives and keeps its speaker until the connection is closed.

Integration: `async_talk(frames)` runs under a lock of its own (`_talk_lock`),
on a connection of its own (`_talk`) opened for each playback and closed at
its end, next to the connection the other operations share, so that it never
waits for a recording being downloaded, a still or a thumbnail:

1. sends the request on the `_TALK` channel and waits for the response; a
   refusal, such as a busy code, is raised then, before any audio is asked
   for, since the audio iterator is first read once the device accepted the
   playback; then sends the tables from `talk_header()`;
2. regroups the audio into frames of 320 bytes (40 ms, `_TALK_FRAME`), the
   last one shorter;
3. sends each frame as one PES when its playback time is less than 0.2 s
   ahead (`_TALK_LEAD`), so the device's buffer never holds more than that;
4. meanwhile reads and discards whatever the device sends, so that a refusal
   or a closed connection stops the playback (`TapoKasaConnectionError` when
   the device ends the stream);
5. waits until the audio has been played plus 1 s (`_TALK_DRAIN`), then
   closes the connection.

Status: **Implemented** (speaker media player). Two-way audio from a
browser is **Not implemented**.

Unconfirmed: whether the device sends its microphone audio on the talk
session in `aec` mode; the integration ignores any part it receives there.

### Hub children

A camera or doorbell paired with a camera hub is reached at the hub's
address, port 8800. The request line names the child and the kind of
stream, in one of two shapes.

**By device id**, for snapshots, live preview and talk:

```http
POST /stream?deviceId=0123456789ABCDEF0123456789ABCDEF01234567&playerId=0f1e2d3c-4b5a-4968-8776-655443322110&type=sdvod&start_time= HTTP/1.1
Content-Type: multipart/mixed;boundary=--client-stream-boundary--
Connection: keep-alive
Content-Length: -1
X-Client-UUID: 0f1e2d3c-4b5a-4968-8776-655443322110

```

| Query member | Value |
|---|---|
| `deviceId` | Device id of the child, as the hub lists it |
| `playerId` | Client identity (the same UUID as `player_id` and `X-Client-UUID`) |
| `type` | `sdvod` for snapshots; `video` for live preview and talk |
| `start_time` | Present and empty for `sdvod` only |

**By MAC address**, for the recordings and thumbnails the hub keeps:

```http
POST /stream?camera_mac=020000C0FFEE&type=download&playerId=0f1e2d3c-4b5a-4968-8776-655443322110&media_type=0 HTTP/1.1
```

| Query member | Value |
|---|---|
| `camera_mac` | MAC address of the child: twelve hexadecimal digits in upper case, without separator |
| `type` | `download` |
| `playerId` | Client identity, as above |
| `media_type` | `0`: recording, `2`: thumbnail, as in the request that follows |

The other headers, the login and the `download` request are the same in both
shapes.

The query is form-encoded (`urlencode`). `X-Client-UUID` is sent only to a
hub. The digest covers `/stream` without the query. The login uses the hub's
challenge and the same TP-Link account password. Because the stream kind is
in the request line, a connection serves one kind only, which is one more
reason why the integration opens a connection per channel.

What each shape brings through a hub, an H200 unless another one is named:

| `type` | Request | Result |
|---|---|---|
| `download`, by MAC address | `download` | Sends recordings: C400 on hub firmware 1.7.7, D235 on 1.6.1. Sends thumbnails: C400 on 1.7.7 |
| `download`, by device id | `download` with `dev_id` | Sends recordings: C425 on 1.7.5, C615F on an H500 on 1.3.24 (see [Recordings stored on a camera hub](#recordings-stored-on-a-camera-hub)) |
| `sdvod`, by device id | `download` | Opens the stream and never sends data: C400 and D230 on 1.7.7 |
| `sdvod`, by device id | `playback` | Sends the recording in real time: C420 on 1.2.18, D230 on 1.7.7 |
| `sdvod`, by device id | `download` with `media_type` 3 | Sends a live snapshot: C420 and D230 (hub firmware not known) |

Integration: a recording or a thumbnail is asked with `type=download` first,
then with `type=sdvod` when the hub sends nothing of it: silence for the 10 s
limit, an empty stream, a refusal or a closed connection. The type that
brought something is kept for the session (`_card_stream` in
`client/media.py`): the next recordings are asked with it first, and the next
thumbnails with it alone, since a hub is also silent for a recording that has
no image. A busy code and a refused password are raised at once, and a
recording that began to arrive is never started again. A child whose MAC
address is unknown is only asked with `type=sdvod`. Status: **Implemented**.

Unconfirmed: which hub firmware serves the `download` request with
`type=sdvod`, the shape the integration falls back on; no device was seen to
send a recording that way. The debug log of a recording played through an
H200 older than 1.6 would tell.

### Recordings stored on a camera hub

An H200 on firmware 1.7.5 serves the recordings it keeps (those of its
paired cameras and those of the Wi-Fi cameras it stores, see
[storage-and-recordings.md](../devices/cameras/storage-and-recordings.md#wi-fi-cameras-stored-on-an-h200))
on TCP 8800 of the hub. It takes the shape by MAC address of
[Hub children](#hub-children), and the fuller one below, which names the
camera by its device id and logs in with SHA-256 alone.

**Request line.** The camera, the kind of transfer and the client are in the
query:

```http
POST /stream?deviceId=0123456789ABCDEF0123456789ABCDEF01234567&type=download&playerId=0f1e2d3c-4b5a-4968-8776-655443322110&media_type=0 HTTP/1.1
Content-Type: multipart/mixed;boundary=--client-stream-boundary--
Connection: keep-alive
Content-Length: -1

```

| Query member | Value |
|---|---|
| `deviceId` | `device_id` of the camera, as the hub lists it. The Tapo app names the camera by `camera_mac` instead; the hub accepts either. |
| `type` | `download` |
| `playerId` | Client identity, the same value as `player_id` in the requests below |
| `media_type` | `0`: recording |

**Login.** The hub challenges as in
[Login](#login-http-digest-with-a-hashed-password), with
`algorithm="SHA-256"`, `qop="auth"` and `encrypt_type="3"`. The secret is
`upper(hex(SHA-256(password)))` of the TP-Link account; the digest is
computed with SHA-256 in place of MD5 (RFC 7616), its `Authorization` header
names `algorithm=SHA-256`, and its `uri`, which HA2 covers, is the whole
request target, path and query. The MD5 digest over `/stream` alone is
accepted as well for `type=download` (H200 on 1.7.7).

**Control parts.** The client then sends JSON parts, as in
[Requests, responses and notifications](#requests-responses-and-notifications),
with `X-Data-Window-Size: 50`:

```json
{"type":"request","seq":1,"params":{"method":"get","download":{"dev_id":"0123456789ABCDEF0123456789ABCDEF01234567","client_id":1,"start_time":"1797681600","end_time":"1797681671","media_type":0,"player_id":"0f1e2d3c-4b5a-4968-8776-655443322110","channels":[0],"streams":[]}}}
```

| Member | JSON type | Value |
|---|---|---|
| `dev_id` | string | `device_id` of the camera |
| `client_id` | integer | `1` |
| `start_time`, `end_time` | string | Unix seconds of the recording, as the search listed them |
| `media_type` | integer | `0` |
| `player_id` | string | Client identity, the `playerId` of the request line |
| `channels` | array of integers | `[0]` |
| `streams` | array | Empty |

- The hub answers with `error_code` and `session_id`; every later part of
  the client carries that session as `X-Session-Id`.
- The recording follows as `video/mp2t` parts, numbered by
  `X-Data-Sequence` from 1. Every 25th part is acknowledged with a
  `stream_sequence` notification carrying `X-Data-Received`.
- Each media part is encrypted as in [Payload encryption](#payload-encryption)
  and carries an HMAC that the client checks. Unconfirmed: the header that
  carries it and the key it is computed with; a capture of a download would
  give them.
- The client sends a heartbeat every 15 s while the transfer runs.
  Unconfirmed: the form of the heartbeat part.
- The hub ends the clip with the `stream_status` notification `finished`.
- A transfer is stopped by the request
  `{"type":"request","seq":2,"params":{"method":"do","stop":"null"}}`.
- A pre-connected session (header `X-Preconn: 1`, request target `/stream`
  without a query) accepts a request and never answers it: a client does not
  use it.

Unconfirmed, each from a single observation:

- An H200 on 1.6.1 whose acceptance carried no nonce in its key exchange
  served the transfer once a `type=playback` session was opened first.
- A hub serves one media session for a camera at a time: while an H500 on 1.3.24
  sent a recording of a C615F, it answered a second session for the same camera
  with the HTTP status 503, after the login and before the key exchange, and the
  download in progress went on. What the 503 means is not known, nor whether the
  limit would be that of the camera or of the whole hub.

Captures of an H200 and of an H500 reading two recordings at once would
confirm them.

Integration: **Partially implemented**. The integration asks for the
recordings of paired cameras by the shape of [Hub children](#hub-children),
without `dev_id`; its digest always names `algorithm=MD5` with
`uri="/stream"`, and it sends no heartbeat and no stop request (`_query`,
`_authorization` in `custom_components/tapo_kasa/client/media.py`).

### Keep-alive, closing and concurrency

- No keep-alive message is known on cameras: the data parts and their
  acknowledgements are the only traffic. A C120 on 1.9.4 takes back the place of
  a client that falls silent with its connection open after about 38 seconds.
  Unconfirmed: whether, and after how long, the device closes a logged-in
  connection on which nothing is under way; timing an idle connection would
  confirm it. The integration reuses an idle connection only while the device
  has not closed it, and opens a new one otherwise.
  The newer shape of hub transfers has a heartbeat every 15 s (see
  [Recordings stored on a camera hub](#recordings-stored-on-a-camera-hub)).
- The integration ends a live preview, a talk or a download by closing the
  connection, which frees the place at once: a C120 on 1.9.4 takes a new
  download 40 ms after it. That C120 also takes the stop request of the newer
  shape of hub transfers, `{"method":"do","stop":"null"}`, and a new download
  0.3 seconds after that request and the close of its connection.
- A device serves a talk session on a second connection while a live
  preview runs on the first (seen on a C225, a C325WB and a D235). `stream1` of
  that D235 over RTSP goes on beside its live preview. Unconfirmed: whether
  every device serves a talk next to a download or a snapshot; one that cannot
  refuses the talk with a busy code.
- A device serves a few media clients at a time and few playback sessions
  (codes `-52405`, `-52407`, `-52417`, `-52435`). A C120 on 1.9.4 serves one
  download and three live views, a download beside a live view included. It
  answers the one too many with `-52405`, then `HTTP/1.0 400 Bad Request`, and
  closes that connection; the transfers under way are not disturbed.
  Unconfirmed: the same count on other models and on a hub.
- TP-Link states that only one device at a time can view the recordings of a
  memory card. The Tapo app holds the media port while it shows the device; the
  playback client identifiers are a small pool too (see `getUserID`).

The integration keeps **at most two connections per device**: one that
stills, thumbnails, recordings and the live preview share, and one of the
speaker. `TapoKasaMediaSession` holds an `asyncio.Lock` for the shared
connection, every operation on it runs under it, and an iterator holds it
until it ends or is closed. That connection is reused for the next operation
of the same channel when the device left it in a known state, replaced for
another channel (the firmware binds a connection to the media type of its
first request), and aborted when a stream was abandoned or failed. The
speaker runs under a lock of its own (`_talk_lock`), on a connection opened
for each playback and closed at its end, since the device keeps its speaker
until then. Leaving the session's context closes both connections; the only
task of the session, which reads the device while the speaker plays,
belongs to that playback.

### Time limits and bounds of the integration

| Bound | Value | Symbol |
|---|---|---|
| Each login step and each wait for the device | 10 s | `DEFAULT_TIMEOUT` (`client/const.py`) |
| Longest head | 64 KiB | `_HEAD_LIMIT` |
| Longest part body | 8 MiB | `_MAX_PART` |
| Longest JSON message | 64 KiB | `_MAX_MESSAGE` |
| Longest authentication header | 2048 characters | `_MAX_PAIRS` |
| Most digits of a length or sequence | 10 | `_MAX_DIGITS` |

| Failure | Exception |
|---|---|
| Password refused, or a padding that does not check out | `TapoKasaAuthError` |
| Request refused with a code | `TapoKasaDeviceError` (with `code`) |
| Device silent beyond the time limit | `TapoKasaTimeoutError` |
| Connection closed or broken | `TapoKasaConnectionError` |
| Malformed or oversized answer | `TapoKasaResponseError` |

Nothing received from the device, no hash, nonce or key, is logged.

## MPEG transport stream content

Downloads, live preview and the speaker all carry an MPEG transport stream
(ISO/IEC 13818-1): 188-byte packets starting with the sync byte `0x47`, each
tagged with a 13-bit packet identifier (PID). The program association table
(PAT) on PID 0 names the program map tables (PMT); each PMT lists the
elementary streams of one program with their stream types. The media service
cuts its stream into parts without regard to packet boundaries: a packet may
straddle two parts.

### Stream types

| Stream type | Content | Notes |
|---|---|---|
| `0x1B` | H.264 video | Most models |
| `0x24` | H.265 video | 4K models; also a D235 on 1.2.2 and a C840 on 1.4.5 in high definition |
| `0x0F` | AAC audio | Seen on a C840 on 1.4.5, whose first program map table leaves it out; read by ffmpeg directly |
| `0x06` | Private data | Opus audio at 48 kHz on a D235 (firmware 1.2.2) |
| `0x90` | G.711 A-law audio | 8 kHz mono; outside the standard range, ignored by common demultiplexers |
| `0x91` | G.711 µ-law audio | 16 kHz on the firmware that uses it; same remark |

- A dual-lens camera describes each lens as a program of its own, and its
  audio as one more program. A single-lens camera may put the audio in the
  program of its video or in a program of its own; a client follows the
  tables rather than assuming either.
- Some single-lens cameras declare an extra `0x90` stream without any data,
  besides the real audio stream.
- The CRC of the tables is not always right on the device side.

### Audio extraction by the integration

`TapoKasaAudioExtractor` (`custom_components/tapo_kasa/client/mpegts.py`)
is fed the decrypted chunks in order and returns the G.711 audio:

- it keeps an incomplete packet for the next chunk and resynchronises on
  the next sync byte after garbage;
- it reads the PAT each time it passes, then every PMT it names, and records
  the stream type per PID (at most 64 streams, `_MAX_STREAMS`);
- it skips packets flagged in error, packets without payload and adaptation
  fields longer than the packet;
- for a PID of type `0x90` or `0x91`, it reassembles the packetised
  elementary stream (PES) across packets, using the PES length, and returns
  each complete PES as a `TapoKasaAudioChunk` (codec `alaw` or `mulaw`,
  presentation time in 90 kHz ticks when present, raw samples);
- a PES without length, bytes beyond the announced length, and sections
  that do not fit one packet are ignored; the table CRCs are not checked.

The recording view writes these samples to a raw audio file next to the
transport stream, so that ffmpeg reads them as a separate input (see
[Recording view](#recording-view)).

### The speaker stream

The speaker takes one program with one A-law stream. `talk_header()` returns
two packets:

| Packet | PID | Content |
|---|---|---|
| PAT | `0x0000` | Transport stream id 1, program 1 on PMT PID `0x1000` |
| PMT | `0x1000` | Program 1, PCR PID `0x1FFF` (no clock reference), one stream of type `0x90` on PID `0x0100`, no descriptors |

Both sections are version 0, current, single-section, followed by their
CRC-32/MPEG-2 (polynomial `0x04C11DB7`, initial value `0xFFFFFFFF`, not
reflected, no final inversion; the check value of the ASCII string
`123456789` is `0x0376E6E7`) and padded with `0xFF` to 188 bytes. The
meaningful bytes, in hexadecimal:

```text
PAT: 47 40 00 10 00  00 b0 0d 00 01 c1 00 00  00 01 f0 00  2a b1 04 b2  (ff padding)
PMT: 47 50 00 10 00  02 b0 12 00 01 c1 00 00  ff ff f0 00  90 e1 00 f0 00  56 31 e8 cd  (ff padding)
```

Each audio frame then goes into one PES (`talk_packets`):

```text
00 00 01 C0            start code, audio stream id 0xC0
LL LL                  PES length = 8 + audio length
80 80 05               flags: PTS only, header data length 5
PP PP PP PP PP         PTS, 90 kHz clock, marker nibble 0x2
<audio>                raw 8 kHz A-law samples
```

- The PTS is `samples_sent_before * 90000 / 8000`, counted from 0 at the
  start of the talk session: a 40 ms frame of 320 samples advances it by
  3600. It wraps at 2^33.
- The PES is cut into 184-byte payloads on PID `0x0100`. The first packet
  sets the payload unit start flag. The last packet is completed by an
  adaptation field of stuffing (length byte, a flags byte `0x00`, then
  `0xFF`), or by the length byte alone when one byte is missing.
- The 4-bit continuity counter runs across all audio packets of the session,
  starting at 0; the tables use their own counter, 0.
- One PES holds at most 65527 bytes of audio (`_MAX_PES_AUDIO`); longer
  audio is split into several PES.

Example: the first frame of 320 bytes of A-law silence (`0xD5`) gives two
packets:

```text
47 41 00 10  00 00 01 c0 01 48 80 80 05 21 00 01 00 01  d5 d5 … (184-byte payload)
47 01 00 31  21 00 ff ff … ff (33 bytes of adaptation field)  d5 d5 … (150 bytes)
```

The next frame starts with PTS 3600 (`21 00 01 1c 21`) and continuity
counter 2.

The device plays a speaker stream whose PTS counts 90 kHz ticks as well as
one whose PTS counts 8 kHz samples. Unconfirmed: whether it reads the PTS at
all, or plays the samples as they arrive.

## Recordings search

The list of recordings is read on the **control channel**, not on the media
port: the requests below are ordinary methods of the camera dialect (see
[requests.md](requests.md)), relayed by the hub for a paired camera. They
exist on devices that list the `playback` component; they need a memory card
(a camera hub records its children on its own card). The integration's
client is `TapoKasaRecordings` in
`custom_components/tapo_kasa/client/recordings.py`.

### Playback client identifier

```json
{"method":"getUserID","params":{"system":{"get_user_id":"null"}}}
```

The answer holds `user_id` (integer, or decimal digits as a string). The
device hands out a few such identifiers only, so a client reads one and keeps
it; the same identifier is the `id` of the day search and the `client_id` of
the media session `download` requests.

| Code | Meaning | Integration (`async_user_id`, `_async_read_user_id`) |
|---|---|---|
| `-71101` | Every identifier in use (a download in progress causes it) | Asked once more |
| `-71102` | Identifier "employed" by another client. Unconfirmed: answered while the Tapo app holds the media port | Not handled: raised, shown as the generic refusal |
| `-71103` | Identifier no longer accepted (answered by the day search) | New identifier, search sent again once, then the identity of the client (`player_id`, see [Identity of the client](#identity-of-the-client)) |

### Days with recordings

```json
{"method":"searchDateWithVideo","params":{"playback":{"search_year_utility":{"channel":[0],"start_date":"20260101","end_date":"20261220"}}}}
```

| Member | JSON type | Value |
|---|---|---|
| `channel` | array of integers | `[0]` |
| `start_date`, `end_date` | string | `YYYYMMDD`, calendar days of the device, both included |

Answer:

```json
{"playback":{"search_results":[{"search_results_1":{"date":"20261218"}},{"date":"20261219"}]}}
```

`playback.search_results[]` lists the days with at least one recording; each
item is either `{"date":"YYYYMMDD"}` or that object wrapped in an object of
one member. An answer without the `playback` member comes from a device
without playback service (`TapoKasaUnsupportedError` in the integration).

The answer of a hub for a range without recordings leaves `search_results`
out (H200 on 1.7.7).

**On a camera hub**, the search takes a time that grows with the range. An
H200 on 1.7.7 with C400 cameras takes about 5 s per year of range and gives up
after about 10 s: the request gets no answer in time. For about a minute after
that, the hub answers every search with an empty result, whatever it holds,
and may not answer other requests. A search since 2000 never succeeds there,
a search by year did for one hub and not for another, and a search by month
does. An H200 with a D230 and a C420 (firmware not known) never answers a
search since 2000 either. Nothing tells the empty answer of a hub that gave up
from the one for a range without recordings. The Tapo app asks for one
calendar month per request (seen in 2023, on a camera reached directly).

Integration (`async_days_until(last)` in `client/recordings.py`):

- A device reached directly is asked for the whole range from 2000-01-01
  (`_FIRST_DAY`) to its own today in one request.
- A camera paired with a hub is asked month by month, the newest first, back
  to January 2022 (`_FIRST_HUB_MONTH`; the first camera hub was sold in 2022).
  The search stops after 12 months when some of them have recordings
  (`_MAX_MONTHS`), and in any case once 20 s have passed (`_SEARCH_LIMIT`). It
  gives back the day from which it can go on, which the media browser shows
  as a last folder: no number of empty months is taken as the end of the
  recordings.
- A month that fails ends the search, as the answers that follow could be
  empty by mistake. The days found so far are kept and the month is left to
  search with the older ones; without any day yet, the error is raised.
- The code `-71105`, which a device gives a search without result, is a month
  without recordings, like an empty answer. Unconfirmed: whether a hub answers
  so to a search of days.
- An empty answer that took 8 s or more (`_GIVEN_UP`) counts as a failure: the
  hub gave the search up, and either answered so itself or broke the
  connection, after which the search is sent again and answered at once. The
  wait behind the other requests to the hub counts in these 8 s. A search the
  hub leaves without any answer for 10 s fails by itself and is not sent again.

Another client that searches a long range at the same time can still leave
months out of the list; opening the folder again a minute later brings them
back.

Unconfirmed: the same limits on an H500, and on an H200 on other firmware. A
timed search over growing ranges would confirm them.

### Identity of the client

A day search names the playback client either by `id`, the playback client
identifier above, or by `player_id`, an identity the client chooses. The
integration tries, in turn (`_IDENTITIES` in `client/recordings.py`):

1. `id` with the identifier kept (`KEPT`);
2. `id` with a new identifier asked with `getUserID` (`RENEWED`), after
   `-71103` or `-71105` on the identifier kept;
3. `player_id` (`PLAYER`), after `-71103` on the new identifier: the 32
   hexadecimal digits, without hyphens, of the random UUID the media session
   of the device carries (`TapoKasaMediaSession.player`, handed to
   `TapoKasaRecordings` by the coordinator; a listing given none draws its
   own).

A device that took `player_id` in its latest day search (`_by_player`) is
searched with it first, then with `id` kept and renewed. `-71105` with an
identity other than the identifier kept, or on a later window, is no result:
that identity is the one the device took.

### Recordings of a day, camera reached directly

```json
{"method":"searchVideoOfDay","params":{"playback":{"search_video_utility":{"channel":0,"date":"20261219","id":5,"start_index":0,"end_index":999}}}}
```

| Member | JSON type | Value |
|---|---|---|
| `channel` | integer | `0` |
| `date` | string | `YYYYMMDD`, day of the device |
| `id` | integer | Playback client identifier |
| `start_index`, `end_index` | integer | Window of the list, both included |

### Recordings of a day, camera paired with a hub

```json
{"method":"searchVideoWithUTC","params":{"playback":{"search_video_with_utc":{"channel":0,"start_time":1797634800,"end_time":1797721199,"id":5,"start_index":0,"end_index":999}}}}
```

`start_time` and `end_time` are Unix seconds (integers) of the first and the
last second of the day in the device's time zone (the example is 19 December
2026 in a UTC+1 zone); the span is 23 or 25 hours
on a daylight saving change day. The integration builds them from the time
zone the device reports (`getTimezone`, `system.basic.zone_id`), falling back
to the time zone of Home Assistant (`_async_time_zone` in
`custom_components/tapo_kasa/media.py`).

### Answer of a day search

```json
{"playback":{"search_video_results":[{"search_video_results_1":{"startTime":1797681600,"endTime":1797681671,"vedio_type":2}},{"startTime":"1797685200","endTime":"1797688800","video_type":1}]}}
```

| Member | JSON type | Meaning |
|---|---|---|
| `startTime`, `endTime` | integer or decimal string | Unix seconds on the device clock |
| `vedio_type` or `video_type` | integer or decimal string | Type of the recording (see below); missing on some firmware |

Each item may be wrapped in an object of one member, as for the days. The
integration (`_recording`) drops an item whose times are not plausible (not
between 1 and 2^32 − 1, or ending before it starts), reads either spelling
of the type, and gives the times back in the device's time zone. The media
session asks for a recording by exactly these two Unix times.

**Paging.** The window is 1000 indexes (`_PAGE_SIZE`); the integration reads
windows until one comes back shorter than 1000 or brings nothing new, at
most 20 windows (`_MAX_PAGES`).

**Codes.**

| Code | Meaning | Integration (`_async_page`) |
|---|---|---|
| `-71103` | Identifier refused | Next identity of the client (see [Identity of the client](#identity-of-the-client)); raised once none is left |
| `-71105` | Search failed: no recording that day, or an identifier the device dropped | First window with the identifier kept: new identifier and search again; with any other identity, the day is empty (then searched by Unix times for a camera reached directly, see below); later window: end of the list |

**Day selection.** A day search also selects that day for the media
session: a device sends nothing of a recording before the day that holds it
was searched.

**Daylight saving time.** On the autumn change day some cameras (C100,
C200, C211, C510W) answer `-71105` to `searchVideoOfDay` for a day that
`searchDateWithVideo` lists. A `searchVideoWithUTC` over the 25-hour local
day returns the whole day on a C510W on 1.3.4 that names the client by
`player_id` (136 recordings). Unconfirmed: that it does on the other models;
the same search on a C211 on 1.2.7 would tell. The integration searches a
day by its date for a camera reached directly, and a first window that finds
nothing by the date is searched once more by Unix times (`_async_span`), over
the local day from midnight to one second before the next midnight, with the
identity the device took: `-71105` again gives an empty day without any log,
any other refusal an empty day logged at debug level ("Search of a day by
Unix times refused, the day is listed without recordings: %s"); refused
credentials, a lost session and a busy device are raised (**Implemented**).

**Playback component version 6.** Some devices whose `playback` component
is version 6 (a C510W on 1.3.4) refuse the `id` form of both day searches
with `-71103`, also after a new identifier; the search then names the client
by `player_id` in place of `id`, and the answer spells the type
`video_type`, as a string. The integration falls back on `player_id` as
described in [Identity of the client](#identity-of-the-client)
(**Implemented**), with the UUID of the media session written as 32
hexadecimal digits. Unconfirmed: that a C510W on 1.3.4 takes 32 hexadecimal
characters of the client's choice, while a C500 on 1.3.5, whose `playback`
component is version 6 as well, and an H200 on 1.7.7 for a paired D230
answer the `id` form; whether a C510W also takes the hyphenated form, and
whether the search must use the same value as the media session; searches
with both forms would confirm it. The search an
H200 runs for the Wi-Fi cameras it stores names the client by `player_id`,
a version 4 UUID with hyphens (see below).

**Wi-Fi cameras stored on a hub.** An H200 searches the recordings it keeps
for a Wi-Fi camera on the hub itself, with `child_device_id` and `player_id`
in `searchDateWithVideo` and `searchVideoWithUTC`, by pages of 100; see
[storage-and-recordings.md](../devices/cameras/storage-and-recordings.md#wi-fi-cameras-stored-on-an-h200).
**Not implemented**.

### Recording types

The same numbers are used for `vedio_type`/`video_type` of a recording, for
`event_type` of a `playback` request, and for the bits of the detection
list's `events_1` (bit *i* set means type *i* + 1, see
[events.md](events.md#detection-list-of-the-memory-card)):

| Type | Meaning | Type | Meaning |
|---|---|---|---|
| 1 | Continuous (timed) recording | 17 | Doorbell call missed |
| 2 | Motion | 18 | Doorbell call answered |
| 3 | Tamper | 19 | Anti-theft |
| 4 | Line crossing | 20 | Face |
| 5 | Area intrusion | 21 | Unfamiliar face |
| 6 | Person | 22 | Unfamiliar person |
| 7 | Baby cry | 23–28 | Baby related detections |
| 8 | Vehicle | 30 | Baby motion |
| 9 | Pet | 31 | Panoramic |
| 10 | Doorbell ring | 33 | Animal |
| 11 | Dog bark | 36 | Carbon monoxide alarm |
| 12 | Cat meow | | |
| 13 | Glass break | | |
| 14 | Smoke alarm | | |
| 15 | Package delivered | | |
| 16 | Package picked up | | |

A missing type is commonly treated as motion (2). The integration only
distinguishes 1 (continuous, no thumbnail) from the rest (`has_thumbnail` in
`custom_components/tapo_kasa/media_view.py`), and treats a missing type as
"no thumbnail".

Unconfirmed: the table beyond types 1, 2, 6 and 8 comes from a single
source; recordings of each detection kind listed on a camera that supports
it would confirm the numbers.

## How the integration uses the media service

### Shared media service per device

`TapoKasaMedia` (`custom_components/tapo_kasa/media.py`) belongs to the
coordinator of the device reached directly, which the coordinators of the
devices paired with it share. It creates on first use one
`TapoKasaDeviceMedia` per device id and returns the same one afterwards,
through `async_media()` of the coordinator of the device:

| Member | Content |
|---|---|
| `session` | `TapoKasaMediaSession(entry host, entry password, child_id=...)`. The password is the TP-Link account password of the entry (`CONF_PASSWORD`). `child_id` is the device id of a camera paired with a hub, whose session then goes to the hub at the entry host; `None` for a device reached directly |
| `recordings` | `TapoKasaRecordings(device, time_zone, player=session.player)`, which keeps the playback client identifier and names the client by the identity of the session when the device asks for `player_id`; its time zone follows the latest `TIMEZONE` read |

Every user of a device's media service (camera stills, the recording view,
the speaker) shares that session: the stills and the recording view take
turns on its shared connection and lock, and the speaker plays on a
connection of its own.
The sessions are left when the entry unloads; a call after that raises a
translated `HomeAssistantError` (`media_closed`). While another device
answers at the address of the entry, a call raises `unexpected_device`: that
device may take the same account, and its pictures and recordings would show
under the name of the first. The session of a camera behind a hub is left
as well when the entry of the hub lets the camera go or leaves it to its own
entry; a call through the coordinator let go raises `request_failed`, even
one that was waiting for its turn, so that no session outlives it.

### Camera stills

`TapoKasaCamera.async_camera_image` (`custom_components/tapo_kasa/camera.py`):

- A camera whose description has `device_still` (the main-lens cameras and
  the still-only camera) asks the media service for a snapshot
  (`_async_take_still`: `async_user_id()` then `async_snapshot`). The still
  is taken by a background task of the entry, so a request that stops
  waiting does not cut the exchange short, and a request made while a still
  is being taken waits for that one.
- A streaming camera waits at most 4 s for it (`_STILL_WAIT`), then falls
  back on a picture of its RTSP stream (`Stream.async_get_image`). The
  second-lens cameras always take their stills from their stream. The next
  key picture is waited for (`wait_for_next_keyframe`): a stream that does not
  play yet has none, and one that stopped keeps the last one it played. The
  stream comes from the relay, so a still takes no session of its own while
  somebody watches.
- A request is given 9 s in all (`_PICTURE_WAIT`), the wait for the device
  included: Home Assistant gives up a still after 10 s with an error of its
  own, which would hide the reason.
- A still-only camera that already has a still waits 4 s as well and shows
  the previous still meanwhile.
- A battery device is asked for a still at most every 600 s
  (`_BATTERY_STILL_INTERVAL` = `BATTERY_UPDATE_INTERVAL`), as every still
  wakes it; a mains device has no minimum interval. After a failure the
  device is not asked again for 1 minute (`_STILL_RETRY`), and a refused
  password does not start the reauthentication of the entry.
- A streaming camera whose device did not deliver 3 stills in a row in time
  (`_STILL_FAILURES`) takes its stills from its stream without asking the
  device for 1 hour (`_STREAM_STILLS`), logged at debug level ("The device
  of %s did not deliver %s stills in a row in time, the stills of the camera
  come from its stream until %s"); after that hour a single failure more
  starts it again, and a still delivered clears the count.
- While another device answers at the address of the entry, there is no
  still, neither from the device nor from the stream: the one kept is
  dropped, one taken meanwhile is thrown away, and another one is due as soon
  as the device itself answers again.
- A request without a still fails with a translated error, so that
  `camera.snapshot` never succeeds without writing its file:
  `unexpected_device` while another device answers at the address,
  `camera_removed` once the camera left Home Assistant or when a still of the
  device was awaited as it left, the trouble the stream is in when it has one
  (see [Errors of the live video](#errors-of-the-live-video)), and
  `camera_no_picture` otherwise.
- The MJPEG view (`handle_async_still_stream`) shows the stills one after the
  other. A missing one does not end it: the next is asked for after the
  interval of the view, one second at least. It ends after 60 s without any
  still (`_VIEW_PATIENCE`), or at once when the camera leaves Home Assistant. A
  still-only camera adds the time its device is left alone after a failure
  (1 minute, 600 s for a battery device), so that the device is asked again
  before the view ends.
  The view of a streaming camera also ends after 15 minutes (`_VIEW_LIMIT`):
  some browsers keep the views of closed pages open, and each of them would
  hold a session of the device for good. Both ends are logged at debug level.

Status: **Implemented**. The snapshot is 640x360 whatever the stream; a
full-resolution still of a streaming camera only comes from its stream
fallback (**Partially implemented**: the HD camera prefers the 640x360
device still).

### Media source

`TapoKasaMediaSource` (`custom_components/tapo_kasa/media_source.py`), named
"Tapo / Kasa" in the media browser:

| Level | Identifier | Content |
|---|---|---|
| Root | empty | One folder per loaded entry that holds a recording device |
| Entry | `<entry_id>` | For a camera or doorbell reached directly, its days at once; for a hub, one folder per paired camera with recordings whose device the entry of the hub owns: a camera with an entry of its own is browsed under that entry alone, except while the hub has taken it over (see [camera-hubs.md](../devices/camera-hubs.md#one-device-per-product)) |
| Device | `<entry_id>/<device registry id>` | Days with recordings, newest first, titled `YYYY-MM-DD`; for a camera paired with a hub, then a folder of the older days when some are left to search (see [Days with recordings](#days-with-recordings)) |
| Older days | `<entry_id>/<device registry id>/-<YYYYMMDD>` | The same list for the days up to that one, titled `… - YYYY-MM-DD`: the title is a date alone, since the folders of a media source have no translation |
| Day | `<entry_id>/<device registry id>/<YYYYMMDD>` | Recordings, newest first, titled `HH:MM:SS - HH:MM:SS` in the local time of Home Assistant |
| Recording | `<entry_id>/<device registry id>/<YYYYMMDD>/<start>/<end>` | Playable video; thumbnail from the recording view when `has_thumbnail` |

- A device has recordings when it is lensed and lists the `playback`
  component (`has_recordings`).
- The identifiers hold the device registry id, never a device id or a MAC.
  They are matched as a whole against strict patterns.
- Resolving a recording gives `PlayMedia("/api/tapo_kasa/recordings/...mp4",
  "video/mp4")`; Home Assistant signs the URL for the player.
- Translated errors: `recordings_invalid_identifier`, `recordings_unavailable`,
  `recordings_in_progress` (a recording that may still be written, see
  [Recording view](#recording-view)),
  `recordings_none` (no day with recordings), `recordings_none_found` (the
  same for a camera paired with a hub, whose empty answer is no proof),
  `recordings_none_older` (the same in a folder of older days),
  `recordings_unknown` (a span
  the device no longer lists), `recordings_unsupported` (no playback
  service), and `unexpected_device`, `media_closed` and `request_failed` of
  the [media service](#shared-media-service-per-device); other client
  failures use the generic error translations.

Status: **Implemented**.

### Recording view

`TapoKasaRecordingView` (`custom_components/tapo_kasa/media_view.py`),
`requires_auth = True`, name `api:tapo_kasa:recordings`:

```text
GET /api/tapo_kasa/recordings/{entry_id}/{device_id}/{day}/{start}/{end}.{mp4|jpg}
```

`HEAD` is answered the same way without the file, for the players that ask
for the headers first; it prepares the file, which the `GET` then finds in the
cache.

| Part | Pattern |
|---|---|
| `entry_id` | `[0-9A-Za-z]{1,64}` |
| `device_id` | `[0-9a-f]{32}` (device registry id) |
| `day` | `[0-9]{8}` (a real date) |
| `start`, `end` | `[0-9]{1,10}`, `start` ≤ `end` |

| Status | When |
|---|---|
| 200 | File served from the cache, with range requests |
| 404 | Unknown entry or device, a device without recordings or owned by another entry, a recording the device does not list for that day or that was erased while its file was produced, or no thumbnail |
| 409 | MP4 of a recording that may still be written and is not cached yet; a cached file is served without that check |
| 502 | The device failed (client error, logged as a warning for MP4 only) |
| 503 | A thumbnail asked while a recording or a listing waits for the same device, an entry unloading or letting the device go meanwhile, or another device answering at the address of the entry |
| 500 | ffmpeg failed to convert |

**Recording in progress.** A device lists a recording before it closes it.
A recording may still be written (`_recording_in_progress`,
`async_in_progress`) when its end, read on the device clock and moved back
by the offset of that clock, is less than 60 s (`_RECORDING_MARGIN`) before
the time of Home Assistant. The offset is the device clock
(`getClockStatus`, `system.clock_status.seconds_from_1970`, read at once
with `async_read_now`) minus the clock of Home Assistant; it stands for 300 s
(`_OFFSET_LIFETIME`) per device, then the clock is read again. A device whose
clock cannot be read gets an offset of 0, which is logged once per entry at
debug level ("Clock of %s not read (%s), its recordings are judged by the
clock of Home Assistant"). So does a device whose address another device
took: the clock of that other device is never read (see
[Retries](requests.md#retries)). The clock offset ONVIF measures is not used.

**Turns.** A device sends only the day it searched last and serves few
playback sessions at a time, and the integration keeps one shared media
connection per device, so everything that reads its card takes turns on one
lock per device (`_DeviceState`); the speaker plays on a connection of its
own. Downloads and listings are urgent; a thumbnail
whose turn comes while an urgent request waits is refused with 503, and the
browser asks for it again later. Thumbnails of a day reuse the listing the
media source has just read for 60 s (`_LISTING_LIFETIME`); a download always
searches its day again right before it starts.

**Conversion to MP4** (`_async_convert`):

1. `async_download` streams the recording; at most 2 GiB is accepted
   (`_MAX_DOWNLOAD`), and an empty download is an error.
2. The transport stream is written to `video.ts`, and the G.711 audio that
   `TapoKasaAudioExtractor` finds to `audio.g711`, by batches of 1 MiB, in
   the executor.
3. The audio rate is the microphone `sampling_rate` the device reports
   (`getAudioConfig`, `audio_config.microphone.sampling_rate`, `"8"` or
   `"16"` kHz), otherwise 8000 for A-law and 16000 for µ-law
   (`_audio_rate`).
4. ffmpeg (the binary of the ffmpeg integration) remuxes, within 600 s
   (`_CONVERSION_TIMEOUT`):

   ```text
   ffmpeg -nostdin -hide_banner -loglevel error
          -protocol_whitelist file -f mpegts -i video.ts
          [-protocol_whitelist file -f alaw|mulaw -ar <rate> -i audio.g711]
          -map 0:v:0 -map 1:a:0 (or -map 0:a:0? without G.711)
          -c:v copy [-tag:v hvc1] -c:a aac -movflags +faststart -f mp4 -y output.mp4
   ```

   The video is copied, with the tag `hvc1` when every video stream declared
   is H.265 (`TapoKasaAudioExtractor.h265`), which is the tag Apple players
   expect; the audio is encoded in AAC; the index is put at the start so that
   playback starts early. Only local files can be read.

Only the first video stream is kept (`-map 0:v:0`): the second lens of a
dual-lens camera is not in the MP4 (**Partially implemented**).

**Cache.** Files are kept under the Home Assistant cache folder,
`cache_path("tapo_kasa", <entry_id>)`, named
`<device registry id>-<start>-<end>.mp4|jpg`. After each addition, files
unused for 3 days, then the least recently used beyond 1 GiB in total, are
deleted, with any work folder an interrupted conversion left behind. The
folder of an entry is deleted with the entry (`async_remove_recordings`).
When the memory card of a device is formatted, the files of that device are
deleted from the folder of every entry (`async_erase_recordings`), since a
camera may have been served by the entry of its hub before its own, under
the same device registry id; when the card is the one of a hub, those of
every device the hub pairs are deleted too. A file being produced meanwhile
is deleted once it is stored, and its request gets 404.

### Speaker media player

`TapoKasaSpeaker` (`custom_components/tapo_kasa/media_player.py`), key and
translation key `speaker`, device class speaker, created when the device
reports `audio_config.speaker.volume` (`getAudioConfig`):

- Features: `PLAY_MEDIA`, `MEDIA_ANNOUNCE`, `BROWSE_MEDIA`, `STOP`,
  `VOLUME_SET`, `VOLUME_STEP`. The volume is the speaker volume setting of
  the device (0–100), written with `setSpeakerVolume`.
- `play_media` accepts a media source item, a text-to-speech message or a
  plain `http`/`https` address. ffmpeg converts it with
  `-protocol_whitelist http,https,tcp,tls,crypto -rw_timeout 10000000`
  before the input and `-vn -sn -dn -ac 1 -ar 8000 -c:a pcm_alaw -f alaw
  pipe:1` after it; the output is read by half-second chunks.
- One second of A-law silence (`0xD5` × 8000, `_LEAD_IN`) precedes the
  audio, as the device needs it to wake its speaker; a battery C425 needs
  between 1 and 2 s.
- The audio goes to `session.async_talk`, on the speaker's own connection,
  so a recording being downloaded or a still being taken does not hold it
  back. The playback runs as a background task of the entry; a new playback,
  `stop` and the removal of the entity end it with its ffmpeg process.
- `play_media` returns once the device accepted the playback, or once the
  playback was stopped before: a refusal raises its translated error once
  the playback ended, `media_player_busy` for a busy code
  (`MEDIA_BUSY_CODES`), the translation of the client error otherwise. A
  failure after the acceptance is logged as a warning ("%s stopped playing
  on its speaker: %s"), since nobody waits for the playback then. Neither a
  refused password nor media the client cannot decrypt starts the
  reauthentication or the reload of the entry.
- Translated errors: `media_player_enqueue` (enqueue is not supported),
  `media_player_unsupported_url`, `media_player_ffmpeg_failed`,
  `media_player_unreadable_media`, `media_player_removed`,
  `media_player_busy`.

The music player of baby monitors (`TapoKasaMusicPlayer`, key
`music_player`) drives the device's own tracks over the control channel and
does not use the media port.

Status: **Implemented**.

## Feature status

| Feature | Devices | Status | Where |
|---|---|---|---|
| Live video over RTSP, HD and SD, both lenses, with one session per stream | Mains cameras and doorbells reached directly, with a camera account | Implemented | `camera.py` `_ACCOUNT_CAMERAS`, `client/rtsp_relay.py` |
| Sound of the live video | Same | Partially implemented: over WebRTC only; HLS and the files of `camera.record` leave it out | `client/rtsp_relay.py` |
| RTP over UDP | Same | Not implemented: the relay reads the device over TCP | `client/rtsp_session.py` |
| Live video of battery devices and hub children (media `preview`) | Battery cameras and doorbells, hub children | Not implemented (`async_live` exists, unused) | `client/media.py` |
| Snapshots from the media service | Every lensed device | Implemented | `camera.py` `_async_take_still` |
| Full-resolution stills | Streaming cameras | Partially implemented: from the stream only when the 640x360 device still fails or times out, and for 1 hour after 3 device stills in a row not delivered in time | `camera.py` |
| Recordings browsing | Lensed devices with `playback` | Implemented | `media_source.py` |
| Recording download and MP4 conversion | Same | Implemented | `media_view.py` |
| Second lens in downloaded recordings | Dual-lens cameras | Partially implemented: first video stream only | `media_view.py` `_remux_command` |
| Recording thumbnails | Detection recordings | Implemented | `media_view.py` `_async_capture` |
| Real-time `playback` | H200 1.2.18 to 1.7.7 | Not implemented: `download` brings the recordings faster | — |
| Recordings and thumbnails of a paired camera (`type=download` by MAC address, then `type=sdvod`) | Camera hubs | Implemented | `client/media.py` `_card_channels`, `_query` |
| Days of a paired camera searched by month | Camera hubs | Implemented | `client/recordings.py` `async_days_until` |
| SHA-256 digest over path and query, `dev_id`, heartbeat and `stop` of the hub transfers | H200 1.7.5 | Not implemented: an H200 on 1.7.7 does without them | `client/media.py` `_authorization` |
| Search with `player_id` (`playback` version 6) | C510W 1.3.4 | Implemented: after `-71103` on the identifier kept and on a new one | `client/recordings.py` `_async_page` |
| Recordings an H200 keeps for Wi-Fi cameras (`child_device_id`) | H200 from 1.6 | Not implemented | — |
| Day search over the UTC span for a camera reached directly (daylight saving day) | C100, C200, C211, C510W | Implemented: once more by Unix times when the search by date finds nothing on its first window | `client/recordings.py` `_async_span` |
| `-71102` (identifier held by the Tapo app) | All | Not implemented | `client/recordings.py` |
| Speaker (talk), on a connection of its own | Every lensed device with a speaker | Implemented | `media_player.py` `TapoKasaSpeaker`, `client/media.py` `async_talk` |
| Two-way audio from the browser | — | Not implemented | — |
| Media encrypted with the firmware secret (`username="none"`) | Unconfirmed | Implemented | `client/media.py` `_key_exchange` |
| Login without challenge (device without cloud account) | C101 1.5.7 | Not implemented | `client/media.py` `_async_login` |
| Transcoded streams | — | Not implemented: the video and the sound are served as the device sends them | — |

## Known-answer vectors

These values let an implementation be checked without a device. Every value
below was computed from the inputs stated with it; the hexadecimal strings
are lower case unless the protocol writes them in upper case.

### Password forms

| Password | Form | Secret |
|---|---|---|
| `cloud` | MD5 | `A1234B3161B4FBFDFB96DD576B65BBEA` |
| `cloud` | SHA-256 | `56681010B753E1ABE52C449D0AAB291B28F1808A3A91B6BAEAA726883BAAD4B0` |
| `wrong` | MD5 | `2BDA2998D9B0EE197DA142A0447F6725` |

### Digest answer

Inputs: realm `TP-LINK IP-Camera`, nonce `f1e2d3c4b5a69788f1e2d3c4b5a69788`,
cnonce `000102030405060708090a0b0c0d0e0f1011121314151617`, opaque
`64943214654649846565646421`.

| Secret | HA1 | HA2 | response |
|---|---|---|---|
| `7124C008CA67E047512F8120C47BB854` (an MD5 form) | `cc4b72f3b030e12b363c8eebda510fc0` | `a09936ba0b87edc637304f0563093321` | `863f40c1eff815c8f6e54d8271f151dd` |
| `7320FF2D9FBC4EDA5FF8AE496978B392AED3F0B8508D3BBD9C060EC6C98389AE` (a SHA-256 form) | `74de6bd2b83a0b408331589f687547ce` | `a09936ba0b87edc637304f0563093321` | `607d1cb057748e7c22aa395e235b7f9c` |
| `A1234B3161B4FBFDFB96DD576B65BBEA` (`cloud`, MD5) | `df129ba908e03641f047c233723445f9` | `a09936ba0b87edc637304f0563093321` | `2d8f90ef1563a9feefd0489bf38e3d7c` |

The first line gives the header:

```text
Digest username="admin",realm="TP-LINK IP-Camera",uri="/stream",algorithm=MD5,nonce="f1e2d3c4b5a69788f1e2d3c4b5a69788",nc=00000001,cnonce="000102030405060708090a0b0c0d0e0f1011121314151617",qop=auth,response="863f40c1eff815c8f6e54d8271f151dd",opaque="64943214654649846565646421"
```

### Key and vector

| Secret | Key-Exchange `username` | Key nonce | key | iv |
|---|---|---|---|---|
| `cloud`, MD5 form | `admin` | `nonce` | `7f25c3485e47023a0d9e4db663ab515d` | `d4450458f96f08ec17f996d9844db796` |
| `cloud`, SHA-256 form | `admin` | `nonce` | `db00092159754fc8a37b657b964b7f56` | `d4450458f96f08ec17f996d9844db796` |
| `wrong`, MD5 form | `admin` | `nonce` | `e4b86ba438aae25e5383647cd55d0504` | `d4450458f96f08ec17f996d9844db796` |
| `cloud`, MD5 form | `admin` | `f1e2d3c4b5a69788f1e2d3c4b5a69788` | `e5d16027648f195912b6ee742d2595e8` | `6c0125bf9c97851fce8b07573768c7dc` |
| `TPL075526460603` (firmware secret) | `none` | `nonce` | `5d3ea6721fb789544c86a0e91a574e45` | `71cda8ecaf172f909cfe0a57cc07e56c` |

The last line is the firmware secret `TPL075526460603`:
`MD5("nonce:TPL075526460603")` gives that key and `MD5("none:nonce")` that
vector.

### AES-128-CBC with PKCS#7

With key `7f25c3485e47023a0d9e4db663ab515d` and iv
`d4450458f96f08ec17f996d9844db796` (`cloud`, MD5, `admin`, `nonce`):

| Plaintext | Ciphertext length | First block | Last block | SHA-256 of the ciphertext |
|---|---|---|---|---|
| 100 bytes `0x00` | 112 | `26bf81b87c3c00c21cfebcadded87f9e` | `e61bdb2d12400acc9581f3d940ba64ad` | `ee19b3d1ba7f545fac2b132c2d911bf956d3fc3d24257b6ac52daef457b6fe8a` |
| 101 bytes `0x01` | 112 | `4b4ac04fe80d8bd6df753ca893d6eb8b` | `d1d7167667800cc8f7995fdcb34bf14b` | `3f264a43885e0749276097ac2f5642ae862e2adfd2e2ef6c6a40493c0c139b01` |
| 112 bytes `0x0C` | 128 | `f9c1b0034e3537ab75bd562a21f07eea` | `55b79b115825521c7b10384975dcc37d` | `c8edc4ede380e9382856261e87cc8be3ed02fc4ba5140d2f688051406b634094` |
| 119 bytes `0x13` | 128 | `762c7f5f810e3c375a85c7075427e75f` | `6d20f1c1be816b78818deb22214e9769` | `7c3ad8a3492304321e35b4b16d45c59a89f3e0afb075a43d56351a1b24aa4a95` |
| `hello` | 16 | `da9b3e40cdbbbfe39cfb37e4aa7ace22` | same | — |

- With the SHA-256 form key `db00092159754fc8a37b657b964b7f56` and the same
  iv, 100 bytes `0x00` encrypt to a ciphertext starting
  `3fdf383604b6c62c92517ba2c21c59f7`.
- With key `e5d16027648f195912b6ee742d2595e8` and iv
  `6c0125bf9c97851fce8b07573768c7dc`, `hello` encrypts to
  `e299380b8bff4d657a227bcac1ab0f01`.
- Decrypting the 112-byte ciphertext of 100 bytes `0x00` with the key of
  `wrong` gives a last block `71708a59814f0d8e2f39666dcd83ca1f`, whose
  padding does not check out: the password is wrong.

### Encrypted transport stream

A 564-byte transport stream made of three packets:

1. PAT `47 40 00 10 00 00 b0 0d 00 01 c1 00 00 00 01 f0 00 00 00 00 00`,
   then `0xFF` to 188 bytes (program 1 on PMT PID `0x1000`, CRC field left
   at zero);
2. PMT `47 50 00 10 00 02 b0 12 00 01 c1 00 00 e1 01 f0 00 90 e1 01 f0 00
   00 00 00 00`, then `0xFF` to 188 bytes (one `0x90` stream on PID
   `0x0101`, PCR on the same PID, CRC field left at zero);
3. PES packet `47 41 01 10 00 00 01 c0 00 b2 80 00 00` followed by the 175
   bytes `0x00`, `0x01`, … `0xAE`.

Its SHA-256 is
`1bd1edc68f19d482c0ec0d3ff51da2dbd7c0b1cb63dbc1bf0a711962d81291f2`. Encrypted
with key `7f25c3485e47023a0d9e4db663ab515d` and iv
`d4450458f96f08ec17f996d9844db796` it gives 576 bytes, first block
`f4c7cb8ebb125a11321a7837e1fed39e`, last block
`5c4a6652a6b2310df8f8cee94dd2b340`, SHA-256
`5720691d59c8f840b5a83f54b2f5aad261909ee6329048742a8637605fad2d21`.
`TapoKasaAudioExtractor` fed the plaintext, in any cut, records PID `0x101`
as type `0x90` and returns one A-law chunk of the 175 sample bytes, without
presentation time.

### Speaker stream

See [The speaker stream](#the-speaker-stream) for the exact bytes of
`talk_header()` and of the first frame.

## Unconfirmed points

- Whether a D260 wired and always on opens RTSP, and whether a D235, a TD25 or
  a D260 wired and always on opens ONVIF.
- Whether every firmware decodes a `%20`-encoded space in the RTSP
  credentials (some firmware may need `+`).
- The sub stream resolution per model, and the number of simultaneous RTSP
  sessions on models other than the C200, the C260 and the C310 (two for
  `stream1` of each).
- Whether a camera hub that records a camera holds one of its RTSP sessions,
  and whether repeated calls to a device that serves no more viewers are what
  freezes the video of the session it serves.
- The timing of the packets on models other than the C260.
- What the RTSP streams become while privacy mode masks the lens, on models
  other than the C110, the C200, the C216, the C225 and the C260.
- How a device provisioned without a cloud account (C101 1.5.7) expects the
  media login, since it answers without a challenge.
- Which devices announce `username="none"` in the key exchange.
- Whether a device stops sending when a window is left unacknowledged.
- Whether `channels` `[1]` gives a snapshot of the second lens.
- Which camera hub firmware sends the recordings of a paired camera to the
  `download` request with `type=sdvod`, whether an H500 takes the shape by MAC
  address, and whether some firmware needs a `type=playback` session first.
- Whether every step of the newer hub login uses SHA-256 (the secret as
  well as HA1, HA2 and the response), the header and key of the HMAC that
  follows each encrypted part, and the form of the 15-second heartbeat.
- The talk modes other than `aec`, and whether the device sends its
  microphone on the talk session.
- Whether the device uses the PTS of the speaker stream.
- Whether and when the device closes an idle media connection.
- How many downloads and live views the media service serves at once on models
  other than the C120, and on a camera hub.
- The duration of the day-range search on an H500, and on an H200 on other
  firmware than 1.7.7.
- The `player_id` form of the day search on a C510W on 1.3.4 (32
  hexadecimal characters, or a hyphenated UUID as well), whether it must
  match the media session's, and which devices of `playback` version 6
  answer the `id` form (a C500 on 1.3.5 among them).
- Whether the search by Unix times returns the autumn daylight saving day
  on the cameras that answer `-71105` to the search by date.
- Whether `-71102` always means that the Tapo app holds the media service.
- The recording type numbers beyond 1, 2, 6 and 8.
