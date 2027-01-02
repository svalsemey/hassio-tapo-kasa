# Camera hubs

This document covers the Tapo camera hubs, the H200 (Tapo Smart Hub) and
the H500 (Tapo Smart HomeBase), and the devices paired with them: battery cameras
(C420 and the other battery models a hub accepts), battery doorbells (D230)
and the sensors and buttons of the sub-GHz range (S200B, T100, T110, T310, T315),
as well as the Wi-Fi cameras and doorbells a hub keeps in a list of its own
(`general_camera_manage`): every camera an H500 holds, and the Wi-Fi cameras
that use an H200 as storage from firmware 1.6. It describes what the hub
itself exposes, how a paired camera or doorbell is reached through the hub,
the limits and refresh constraints this imposes, the events, and how the
integration models the hub and its children, including a camera or doorbell
that also has a config entry of its own.

The camera dialect itself (identity, components, answer shapes, value
encodings) is described in [cameras/README.md](cameras/README.md); the sensor
hubs of the smart dialect (H100, KH100) are in [hubs.md](hubs.md) and their
children in [hub-children.md](hub-children.md). The H110 infrared gateway,
which shares the `SMART.TAPOHUB` family string, has nothing to do with
camera hubs and is documented in [ir-hubs.md](ir-hubs.md). The KH300, the
Kasa hub of the KC300 battery cameras, is not a Tapo camera hub: no family,
dialect or control channel is known for it, and it is Not supported (see
[cameras/README.md](cameras/README.md#related-kasa-devices-on-port-19443)).

## Models and identification

| Model | Name | Family | Transport | Firmware seen | Children | Status |
|---|---|---|---|---|---|---|
| H200 | Tapo Smart Hub | `SMART.TAPOHUB` | Camera dialect over HTTPS, TCP 443, secure password login (`encrypt_type` `["3"]`); one on 1.7.5 refuses the SPAKE2+ login of TPAP (`-40401`) | 1.2.23, 1.3.0, 1.3.2, 1.3.3, 1.3.6 (EU and US), 1.6.1, 1.6.5, 1.7.5 and 1.7.7 (EU), hardware 1.0 | Battery cameras (C400, C420), battery doorbells (D230), sub-GHz sensors and buttons (S200B, T100, T110, T310, T315) in its child list; from firmware 1.6, Wi-Fi cameras that use it as storage in its list of cameras listed apart | Supported |
| H500 | Tapo Smart HomeBase | `SMART.TAPOHUB` | Camera dialect over HTTPS, TCP 443, secure password login (`encrypt_type` `["3"]`) on the firmware seen; TPAP when announced | 1.3.8, 1.3.18 and 1.3.20 (EU), 1.3.12 and 1.3.18 (US), 1.3.24, hardware 1.0 | Wi-Fi and battery cameras and doorbells, listed apart from its child list; sub-GHz sensors in its child list (a T100 seen), which may come without any list (see [Answers without a list](#answers-without-a-list)); Unconfirmed: sub-GHz buttons, switches and radiator valves | Supported |

A camera hub reports the same family string as the sensor hubs
(`SMART.TAPOHUB`). What tells them apart is the transport announced at
discovery (`mgt_encrypt_schm`): a camera hub announces HTTPS
(`is_support_https` true) with the camera login (`encrypt_type` `["3"]`) or
TPAP, while a sensor hub announces KLAP or the older AES scheme over HTTP 80.
After login, the kind follows the camera dialect rule: a `device_type` that
ends with `HUB` is a hub.

The hub is mains powered and connects to the LAN by Ethernet or Wi-Fi. It
talks to its children over two radio links: a sub-GHz link (component
`subg`; the child list reports its signal as `subg_cam_rssi` and
`subg_hub_rssi`) and a private Wi-Fi network of its own, on which each
camera has an address (`ipaddr`). Unconfirmed: which link carries which
traffic; the battery cameras are believed to be woken over the sub-GHz link
and to send their video over the private Wi-Fi network. The hub records the
video of its cameras on its own SD card (`hubRecord`, `hubPlayback`), rings
for its doorbells, and sounds a siren.

## What the hub exposes

### Identity

`getDeviceInfo` (`{"device_info": {"name": ["basic_info"]}}`) answers the
common members of [cameras/README.md](cameras/README.md#identity-getdeviceinfo)
plus members of its own, and repeats the whole object under an `info`
sibling of `basic_info`:

```json
{
  "device_info": {
    "basic_info": {
      "device_type": "SMART.TAPOHUB",
      "device_model": "H200",
      "device_info": "H200 1.0",
      "device_name": "Hallway hub",
      "device_alias": "Hallway hub",
      "hw_version": "1.0",
      "sw_version": "1.3.6 Build 240829 Rel.71119n",
      "mac": "00-00-5E-00-53-20",
      "dev_id": "89ABCDEF0123456789ABCDEF0123456789ABCDEF",
      "oem_id": "00112233445566778899AABBCCDDEEFF",
      "hw_id": "FFEEDDCCBBAA99887766554433221100",
      "avatar": "hub_h200",
      "has_set_location_info": 0,
      "latitude": 0,
      "longitude": 0,
      "region": "EU",
      "product_name": "Tapo Smart Hub",
      "status": "configured",
      "bind_status": true,
      "child_num": 1,
      "need_sync_sha1_password": 0,
      "local_ip": "192.0.2.20"
    },
    "info": {"device_type": "SMART.TAPOHUB", "…": "same members as basic_info"}
  }
}
```

| Member | Type | Meaning |
|---|---|---|
| `product_name` | string | Commercial name, `Tapo Smart Hub` on the H200. |
| `status` | string | Setup state, `configured` once set up. |
| `bind_status` | boolean | Bound to a TP-Link account. |
| `child_num` | integer | A count kept by the hub. It leaves the sub-GHz devices out: an H500 on firmware 1.3.18 reported 3 with three cameras while its child list held a T100 motion sensor. Unconfirmed: it counts the camera-class devices attached to the hub (cameras and doorbells, whichever list holds them); the hubs of [Child list and count](#child-list-and-count) agree with this, but the vendor never says so. It may disagree with the child list in either direction, so a client never compares the two. |
| `need_sync_sha1_password` | integer | Unconfirmed: believed to tell whether the hub waits for a password hash to hand to its children; its value after a password change would confirm it. |
| `local_ip` | string | Address of the hub on the LAN. |

The `info` sibling carries the same members; a client reads `basic_info`.

### Components

Components of an H200 on firmware 1.3.6:

| Component | Function |
|---|---|
| `childControl` | Child list and child relay (`getChildDeviceList`, `getChildDeviceComponentList`, `controlChild`) |
| `childInherit` | Unconfirmed: believed to let children inherit settings of the hub (time zone, account) |
| `childQuickSetup` | Pairing of new children |
| `subg` (version 2) | Sub-GHz radio |
| `siren` (version 2) | Siren of the hub |
| `ringLog` | History of doorbell rings |
| `hubRecord`, `hubPlayback` | Recording on the SD card of the hub, for its paired cameras and for the cameras it lists apart (see [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)), and playback of those recordings. `hubRecord` is listed from firmware 1.3.2, `hubPlayback` from 1.3.6 |
| `sdCard` (version 2), `dataDownload`, `playback` (version 6) | SD card and download of recordings |
| `matter` | Matter support (setup code and payload). Unconfirmed: which children it bridges |
| `localSmart` | Unconfirmed: believed to run automations between children locally |
| `preWakeUp` | Unconfirmed: waking a child ahead of a request |
| `dateTime` | Date and time |
| `deviceLoad` | Unconfirmed: load of the hub (number of children it carries) |
| `supportRE` | Unconfirmed: believed to allow the hub to work through a range extender |
| `testSignal`, `testChildSignal` | Signal test of the hub and of a child |
| `generalCameraManage` | Cameras and doorbells the hub lists apart from its child list, by `getGeneralDeviceList`: the Wi-Fi cameras that use an H200 as storage, every camera and doorbell of an H500 (see [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)) |
| `led` | Status LED |
| `firmware` (version 2), `system` (version 4), `diagnose`, `account`, `deviceShare`, `iotCloud`, `quickSetup` | Common functions, as on cameras |

### Common reads the hub answers

The hub answers the common reads of the camera dialect with the shapes of
[cameras/README.md](cameras/README.md#answers-of-the-common-reads), with
these differences:

| Read | Answer of the hub |
|---|---|
| `getConnectionType` | `{"link_type": "ethernet"}` when wired: no Wi-Fi member at all. |
| `getDeviceIpAddress` | `{"network": {"wan": {"ipaddr": "192.0.2.20", "netmask": "255.255.255.0", "gateway": "192.0.2.1", "proto": "dhcp"}}}` |
| `getTimezone` | `{"system": {"basic": {"timezone": "UTC+01:00", "zone_id": "Europe/Paris"}}}`: no `timing_mode`. |
| `getClockStatus`, `getDstRule`, `getDiagnoseMode` | Same as a camera. |
| `getFirmwareUpdateStatus`, `getCloudConfig`, `getFirmwareAutoUpgradeConfig` | Same as a camera; `random_range` is an integer. |
| `getReboot` | Same as a camera. |
| `getLedStatus` | `{"led": {"config": {".name": "config", ".type": "led", "enabled": "on"}}}`: meta keys present. |
| `getAlertConfig` | `{}`: the hub has no alarm on detection. |
| `getUserID` | `{"user_id": 1}` (identifier of a playback client). |
| Detection, image, audio, video, motor reads | Not answered (the hub has no lens). |

### Storage

The SD card of the hub holds the recordings of its cameras. The C400, C420
and D230 of its child list have no card slot, and record on the card of the
hub: the recordings of a C400 and of a D230 were listed and played through an
H200 on firmware 1.7.7, and TP-Link states that the card of a C420 is the one
of its hub. Unconfirmed: where a camera of the child list that has a slot of
its own records (see [Unconfirmed points](#unconfirmed-points)).

```json
{"method": "getSdCardStatus", "params": {"harddisk_manage": {"table": ["hd_info"]}}}
```

Answer of a hub without card:

```json
{"harddisk_manage": {"hd_info": [{"hd_info_1": {"disk_name": "1", "status": "offline",
                                                "detect_status": "offline", "loop_record_status": "1"}}]}}
```

A hub without card reports four members only: the name and state of the card
(`disk_name`, `status`, `detect_status`) and `loop_record_status` (`"1"`
with or without a card; see
[cameras/storage-and-recordings.md](cameras/storage-and-recordings.md#memory-card)
for its meaning).

An H200 with a card answers twelve members, all strings (firmware 1.2.23,
1.3.0 and 1.3.3):

```json
{"harddisk_manage": {"hd_info": [{"hd_info_1": {
  "disk_name": "1", "loop_record_status": "1", "rw_attr": "rw", "total_space": "238.23 GB",
  "write_protect": "0", "type": "local", "status": "normal", "detect_status": "normal",
  "percent": "100", "free_space": "192.46 GB", "video_total_space": "226.32 GB",
  "video_free_space": "180.55 GB"}}]}}
```

- The sizes are written with a space before the unit, where cameras write
  `238.2GB`. The H500 writes the sizes of its disk the same way, in the same
  twelve members (see [H500](#h500)).
- `percent` is `"100"` on an almost empty card as on a used one: it tells
  nothing of the space in use, which comes from the sizes.

The integration reads a size with or without the space before its unit
(`_SIZE` in `custom_components/tapo_kasa/sensor.py`), in binary multiples as
for a camera, and computes the usage from the sizes.

An H200 tells the space each of its cameras uses on the card with
`getSdCardChildUsedSpace` and `{"harddisk_manage": {"device_list": []}}`,
which answers
`{"harddisk_manage": {"device_list": [{"device_id": "<child id>", "used_space": "140.50 MB"}]}}`,
one entry per camera (two C420 seen). The integration does not send this
read (**Not implemented**).

Besides the recordings of its paired cameras, the card of an H200 on
firmware 1.6 or later holds those of the Wi-Fi cameras that store on it,
and the disk of an H500 those of the cameras it lists apart from its child
list (see [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)).

Circular recording (overwrite the oldest recordings when the card is full)
is read with `getCircularRecordingConfig` and
`{"harddisk_manage": {"name": "harddisk"}}`, which answers
`{"harddisk_manage": {"harddisk": {"loop": "on"}}}`, and written with
`setCircularRecordingConfig` and
`{"harddisk_manage": {"harddisk": {"loop": "off"}}}` (or `"on"`), as on a
camera (see
[cameras/storage-and-recordings.md](cameras/storage-and-recordings.md#loop-recording)).

Formatting the card is `formatSdCard` with
`{"harddisk_manage": {"format_hd": "1"}}`; a hub without card refuses it with
`-52409`. A format made from Home Assistant also deletes the recordings and
thumbnails it had cached of every device of the hub. Recording search and download are described in
[cameras/storage-and-recordings.md](cameras/storage-and-recordings.md).

### Siren

The siren reads of a hub take `{"siren": {}}` as parameters and answer flat:

| Read | Answer |
|---|---|
| `getSirenStatus` | `{"status": "off", "time_left": 0}`: whether the siren sounds, and the seconds left. |
| `getSirenConfig` | `{"siren_type": "Alarm 2", "volume": "4", "duration": 120}`: sound, volume (a number as text), duration in seconds (integer). The volume runs from 0 to 10 and the duration up to 6000 seconds. Unconfirmed: what volume 0 does (mute, lowest level or refusal); a write of volume `"0"` followed by a siren start would confirm it. |
| `getSirenTypeList` | `{"siren_type_list": ["Doorbell Ring 1", …, "Doorbell Ring 10", "Phone Ring", "Alarm 1", "Alarm 2", "Alarm 3", "Alarm 4", "Dripping Tap", "Alarm 5", "Connection 1", "Connection 2"]}`: 19 sounds on the H200. |

| Write | Parameters |
|---|---|
| `setSirenStatus` | `{"siren": {"status": "on"}}` or `"off"`: sound or stop the siren. A start answers the seconds left (`{"time_left": 60}` seen on an H200). |
| `setSirenConfig` | `{"siren": {"siren_type": "Alarm 1"}}`, `{"siren": {"volume": "6"}}`, `{"siren": {"duration": 60}}`, or several settings in one request (`{"siren": {"siren_type": "Alarm 1", "volume": "6", "duration": 60}}`), each value with the type it is read with. |

A sounding siren stops by itself once its duration has passed. Details of
alarms in [cameras/alarm.md](cameras/alarm.md).

### Chime functions

The sound list of the hub holds ten doorbell tones (`Doorbell Ring 1` to
`Doorbell Ring 10`), and the hub rings for its doorbells: an H200 rang for
its D230 while both were cut off from the vendor cloud, and an H500 for a
D235, together with a D100C chime. TP-Link asks for the hub to be added as a
chime of the doorbell in the Tapo app when a D230 paired with an H500 does
not ring on it.

Who announces a ring on the LAN depends on the doorbell (see
[events](#events)):

- **D230 paired with an H200:** the hub sends the ring announcement to UDP
  port 20005 from its own address, since the doorbell has no address on the
  LAN. Nothing is announced while the hub restarts, which takes an H200 off
  the network for about one minute and an H500 for about two.
- **Wi-Fi doorbell:** it sends the announcement itself, from its own address,
  when a hub rings for it as when a chime does (a D260 seen with an H100).

Unconfirmed: that an H500 announces the rings of a D230 paired with it the
way an H200 does, that the hub keeps a ring history (`ringLog`), the read of
that history, and how the tone and volume it plays are chosen per doorbell;
the requests of the Tapo app and a capture of a press would confirm them. An
H500 lists the components `chime` (version 2) and `ringLog` (version 1), but
on firmware 1.3.20 no read of the chime, of the ring history or of the event
centre (`eventCenter`) answered, every name tried being refused with
`-40106`, and no section of the `subg` module, which carries the link to its
battery doorbells, is readable on the LAN. The D100C chime is a separate
device, see [chimes.md](chimes.md).

### Matter

The H200 supports Matter (`matter` component). Its setup information is
read with `getMatterSetupInfo` and the parameters `{"matter": {}}`, which
answers flat:

```json
{"setup_code": "00000000000", "setup_payload": "MT:0000000000000000000"}
```

`setup_code` is the 11-digit manual pairing code, `setup_payload` the QR
code payload. Both are secrets that let anyone pair the hub with a Matter
controller: never log them nor expose them. The read may fail: an H200
capture lists the component without any answer to the read. Unconfirmed:
the error code of a hub that lists `matter` but is not provisioned; the
answer of such a hub would confirm it.

An H500 answers `getMatterSetupInfo` the same way, both members as strings.
It also lists `matterControl` (version 1): it can act as a Matter
controller of the home, and its identity tells its role with two members
the H200 lacks. `matter_controller_occupation` names the role (`leader`
seen), and `matter_controller_leader_dev_id` the `dev_id` of the device
that leads the Matter controllers of the home: when the hub leads them
itself, this member holds its own `dev_id`, whole. It is an identifier like
`dev_id` and is masked wherever `dev_id` is, in logs and diagnostics alike.
Unconfirmed: the other values of the role, and what the hub reports when
another device leads.

Integration: the setup information is never read (**Not implemented**).
The diagnostics mask `matter_controller_leader_dev_id`, `setup_code` and
`setup_payload` wherever they appear, with `dev_id` and `device_id`
(`TO_REDACT` in `custom_components/tapo_kasa/diagnostics.py`), so that
neither the hub's identifier nor that of another leader appears in them.

### H500

The H500 answers like the H200, with these differences (firmware 1.3.8,
1.3.12, 1.3.18 and 1.3.20, hardware 1.0):

| Aspect | H500 | H200 |
|---|---|---|
| Discovery | `device_type` `SMART.TAPOHUB`, `device_model` `H500`, `encrypt_type` `["3"]`, `encrypt_info.sym_schm` `AES`, `mgt_encrypt_schm.is_support_https` true, `http_port` 443, `is_support_iot_cloud` true; adds `sv` 1 and has no `firmware_version`. The encrypted block also carries `connect_ssid`, `connect_type` (`wired` seen), `device_id`, `owner` and `sd_status` | Same, with `firmware_version` and without `sv` |
| Identity | `basic_info` and `info` identical, 25 members each: `avatar` (`hub_h500`), `bind_status` (boolean), `child_num` (integer), `dev_id`, `device_alias`, `device_info` (`H500 1.0`), `device_model`, `device_name`, `device_type`, `has_set_location_info` (integer), `hw_id`, `hw_version`, `latitude` and `longitude` (integers, the place of the home), `local_ip`, `mac`, `matter_controller_leader_dev_id` (an identifier, see [Matter](#matter)), `matter_controller_occupation` (`leader` seen), `need_sync_sha1_password` (integer), `oem_id`, `product_name` (`Smart HomeBase`), `region` (`EU`, `US`), `status` (`configured`), `subg_phyid` (short text), `sw_version` (`<major>.<minor>.<patch> Build <YYYYMMDD> rel.<number>`). Unconfirmed: the meaning of `subg_phyid`, whose values begin with `f863` on a European unit and `f920` on American ones, as the sub-GHz band of each region does | `product_name` `Tapo Smart Hub`, `avatar` `hub_h200`; no Matter role, no `subg_phyid` |
| `child_num` | 0, 1, 2, 3 and 6 seen, each time the number of cameras attached: 0 on a hub without camera and 1 once one was paired after a factory reset, 2 with two C260, 3 with three cameras and a T100 sensor, 6 with six cameras | 0, 1 and 2 seen |
| Child lists | No camera seen there. A hub on 1.3.18 with a T100 motion sensor paired answered the child list with that sensor, in the entry shape of a smart hub (`sum` 1), and the component list with its components. Otherwise both reads answer `{"start_index": 0, "sum": 0}`, without their list member, inside a successful answer, on every firmware whose answer is known (1.3.12, 1.3.18, 1.3.20): with cameras paired or none, whatever `child_num` says, at every read, through factory resets and new pairings, and whatever way a camera was attached (bound to the hub for storage or paired with it directly). No answer is known on 1.3.8. See [Answers without a list](#answers-without-a-list) | Complete lists |
| Cameras and doorbells | Listed apart, by `getGeneralDeviceList` (component `generalCameraManage`, listed on every firmware seen), with 16 members per device (see [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)). The read and its answer were seen on 1.3.20 only. One American hub on 1.3.18, with six cameras, refused the read as a method it does not support (`-40106`) while it answered its child lists. Unconfirmed: the reason, since the parameters of that request are not known and another shape may be accepted | Battery cameras and doorbells in the child list; from firmware 1.6, the Wi-Fi cameras that store on it listed apart |
| Relay | Unconfirmed: on 1.3.20, `controlChild` aimed at a camera the hub lists apart answers `-50021` (model not supported) for every method, whereas on 1.3.18 it may work with a `device_id` known from elsewhere. The recording searches name such a camera inline instead, with `child_device_id` (its `device_id`) and `child_device_mac` inside the module of the method (seen for `searchVideoWithUTC` and `searchDateWithVideo`) | `controlChild` to every camera of the child list |
| Cameras on the LAN | A camera attached to an H500 keeps its own address on the LAN and is reached directly, as a camera of its own, while it is on the home Wi-Fi (C260 and C530WS seen, and cameras of hubs on 1.3.8 and 1.3.18) | The cameras and doorbells on the private Wi-Fi of the hub have no address on the LAN (C420, D230); those that only store on it keep theirs (see [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)) |
| Categories it can pair | `getSupportChildDeviceCategory` (1.3.18): `ipcamera`, `subg.plugswitch`, `subg.trigger`; no `subg.trv`. TP-Link states that the H500 takes the S210 and S220 (hardware 1.10 and later), the T110, T310 and T315 (hardware 1.20 and later), the T100, the T300, the smart buttons and, from firmware 1.3.20, the T150, and that a KE100 valve needs a KH100 (an H100 pairs one all the same, see [hub-children.md](hub-children.md)). Unconfirmed: whether an H500 accepts a radiator valve: this list leaves them out, while one home has a valve paired with an H500 | No answer known |
| Login | The user name `admin` with the password of the TP-Link account is accepted, and on 1.3.18 the e-mail address of the account is refused (`-40401` with the inner code `-60502`, without `sec_left`). Unconfirmed: the same refusal of the e-mail address on 1.3.20, and on 1.3.12 the e-mail address met the same refusal before another attempt succeeded. Third-Party Compatibility may have to be switched on in the Tapo app before the first local login | User name `admin` |
| Connection | `getConnectionType`: `link_type` `ethernet`; on Wi-Fi, `link_type` `wifi` with `rssiValue` (integer) and `ssid` | Same |
| Storage | Component `hardDisk` 1 instead of `sdCard` 2: a built-in disk. `getSdCardStatus` answers `harddisk_manage.hd_info`, a list of one object keyed `hd_info_1` with twelve members, all strings: `detect_status`, `disk_name`, `free_space`, `loop_record_status`, `percent`, `rw_attr`, `status`, `total_space`, `type`, `video_free_space`, `video_total_space`, `write_protect`; the sizes are a number, a space and a unit (`"<n> GB"`). `getCircularRecordingConfig`: `harddisk_manage.harddisk.loop` `on` | The same twelve members with a card, four without one (see [Storage](#storage)) |
| Siren | Component `siren` 2. `getSirenConfig`: `duration` an integer (300 seen), `siren_type` one of the sounds, `volume` a digit written as text (`"6"`); `getSirenStatus`: `status` (`off`) and `time_left` (integer); `getSirenTypeList`: `siren_type_list`, the same 19 sounds as the H200 (`Doorbell Ring 1` to `Doorbell Ring 10`, `Phone Ring`, `Dripping Tap`, `Alarm 1` to `Alarm 5`, `Connection 1`, `Connection 2`) | Same shapes |
| Chime, ring history, events | Components `chime` 2, `ringLog` 1 and `eventCenter` 2 listed; Unconfirmed: none of their reads answered on 1.3.20 (see [Chime functions](#chime-functions)) | `ringLog` |
| Matter | Components `matter` 1 and `matterControl` 1; `getMatterSetupInfo` answers `setup_code` and `setup_payload`, two strings and two secrets (see [Matter](#matter)) | `matter` only |
| Firmware | `getFirmwareAutoUpgradeConfig`: `auto_upgrade.common` with `enabled` `on`, `random_range` an integer (30 or 120), `time` as `HH:MM`; `getFirmwareUpdateStatus`: `cloud_config.upgrade_status` with `state` `normal` and `lastUpgradingSuccess` a boolean | Same |
| Other reads answered | `getAlertConfig` (`{}`), `getClockStatus` (`system.clock_status` with `local_time`, a string, and `seconds_from_1970`, an integer), `getTimezone` (`system.basic` with `timezone` as `UTC±HH:MM` and `zone_id` an IANA zone name, both of which tell the region of the home), `getLedStatus` (`led.config` with `.name`, `.type` and `enabled`), `getMediaEncrypt` (`cet.media_encrypt.enabled`); on 1.3.20 also `getConnectStatus` (`onboarding.get_connect_status` with `current_ssid`, `err_code` and `status`) and `scanApList` (`onboarding.scan.ap_list`, objects with `auth`, `bssid`, `encryption`, `rssi` and `ssid` in Base64, next to `public_key` and `wpa3_supported`) | Same family of reads |
| Components | 41 on 1.3.8; 44 on 1.3.12, which adds `audioSourceCapability`, `setDetailLanguage` and `tssDeviceManage`; 46 on 1.3.18, which also adds `eventCenter` 2 and `recordDownload` 2; 47 on 1.3.20, which adds `support_presence_sensor`. `localSmart` is at version 1 on 1.3.8 and 1.3.12, 2 on 1.3.18 and 1.3.20. Against the H200, the H500 adds `AIEnhance`, `aovStorage`, `audioSourceCapability`, `chime` 2, `eventCenter` 2, `faceDetection`, `faceTracking`, `hardDisk`, `matterControl`, `migrate`, `mirrorscreen`, `multiLensCamMgmt`, `playbackDelete`, `recordDownload` 2, `setDetailLanguage`, `snapshot` 2, `tssDeviceManage`, `usbsharemanage`, `usrDefAudio` and `support_presence_sensor`; `hubRecord` and `localSmart` at version 2; no `sdCard`. 1.3.20 lists among others `childControl` 1, `childQuickSetup` 1, `childInherit` 1, `subg` 2, `generalCameraManage` 1, `hubRecord` 2, `hubPlayback` 1, `playback` 6, `system` 4 and `firmware` 2 | See [Components](#components) |
| Detections of its cameras | Unconfirmed (firmware 1.3.20): known only from the detection list of the recordings (`searchDetectionList`), each item with `alarm_type` and `events_1`, a bit mask of everything that fired together; 17 is a doorbell press (checked against a real press of a TD21), 19 a theft or a tamper, 8 a vehicle, 9 a pet, 20 a recognised face (the only one with a `face_id`), 2 a motion (present on nearly every item); 6 is believed to be a person and 22 an unknown face; 10 always comes with 17 and has no known name. No faster source of events (ring history, event centre) answers on the LAN | See [Events](#events) |

The child lists matter most: no H500 was seen to list a camera there, and
one answers its two child reads with the same counters whether or not
cameras are attached, so neither an answer without the list member nor
`child_num` tells what the hub holds. Its cameras and doorbells are in its
list of cameras listed apart. An H500 lists its sub-GHz devices in its
child list: one on firmware 1.3.18 answered a T100 motion sensor there
(`sum` 1), in the entry shape of a smart hub (`model`, `nickname` in
Base64, `type` `SMART.TAPOSENSOR`, `status` `online`), while its
`child_num` was 3 with three cameras recording on it. Unconfirmed: whether
an H500 can hold cameras in its child list at all.

Integration: an H500 is identified and driven like an H200.
Its child reads answered without their list member give no list read in
full (see [Answers without a list](#answers-without-a-list)): its first
connection succeeds with no child, the children already known are kept as
they were, and nothing is added or removed, whatever `child_num` says, which
the integration reads nowhere. Its cameras and doorbells come from its list
of cameras listed apart, each a device of its own in the entry of the hub
(see [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)).
An H500 that refuses that read as a method it does not have or parameters it
does not take, as one on 1.3.18 did, at any read before it answered the list
on the connection, is taken not to have the list: it is not asked again until
a new connection or another firmware, and has no camera listed apart within
reach meanwhile. One that fails the read in any other way, a lost session
included, is asked again after each hold, the cameras it listed earlier on the
same connection being kept as they were meanwhile; one that never answered it
shows no camera in its entry.
Entries of category `camera` and `ipcamera` in a child list both become
cameras or doorbells, told apart by their family and their model
(`_child_kind` in `custom_components/tapo_kasa/client/device.py`, with the
rule of [doorbells.md](doorbells.md#telling-a-doorbell-from-a-camera)), and
`subg.` entries become sub-GHz children as on an H100.

## Paired devices

### Child list: `getChildDeviceList`

```json
{"method": "getChildDeviceList", "params": {"childControl": {"start_index": 0}}}
```

Flat answer, paged:

```json
{
  "start_index": 0,
  "sum": 2,
  "child_device_list": [
    {"device_id": "0123456789ABCDEF0123456789ABCDEF01234567", "category": "camera", "…": "…"},
    {"device_id": "FEDCBA9876543210FEDCBA9876543210FEDCBA98", "category": "subg.trigger.temp-hmdt-sensor", "…": "…"}
  ]
}
```

- `start_index` is the index of the first entry of the page, `sum` the total
  number of children. A page holds up to 10 entries; the next page is asked
  with `start_index` set to the number of entries read so far. A firmware
  that ignores `start_index` answers the first page again: a page whose
  `start_index` is not the one asked ends the list.
- Cameras and doorbells, sensors and buttons all appear in the same list,
  with two different member sets. `category` tells them apart: `camera` for
  cameras and doorbells, a dotted sub-GHz category for the others (for
  example `subg.trigger.temp-hmdt-sensor` for a T315).
- `device_type` does not always tell a doorbell from a camera. An H200 on
  firmware 1.3.3 and 1.3.6 lists a D230 of hardware 1.0 (firmware 1.1.16 and
  1.1.17) as `SMART.IPCAMERA`, the family of the cameras, and a D230 of
  hardware 1.20 (firmware 1.1.19) as `SMART.TAPODOORBELL`. The entries have
  the same members otherwise, and `device_model` is `D230` in all of them:
  the model tells the doorbell (see
  [doorbells.md](doorbells.md#telling-a-doorbell-from-a-camera)).
- Some cameras and doorbells are listed by another read,
  `getGeneralDeviceList`, and not by this one: the Wi-Fi cameras that use an
  H200 from firmware 1.6 as storage, and every camera and doorbell of an
  H500 (see
  [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)).
- A list that ends before `sum` (an empty page, a page whose `start_index`
  is not the one asked, or a client's page cap) is incomplete, not shorter:
  the children beyond it are unknown, not gone. Unconfirmed: the hub of a
  C400 version 2 kit reported `child_num` 2 with an empty child list; the
  same read repeated on that hub would show whether the list comes back.
- An H200 kept busy by a long recording search may fail the read of its
  child list meanwhile, and answers the next ones (one hub on 1.7.7; see
  [Limits](#limits)).
- While a child is being paired, a page can come without its
  `child_device_list` member. Unconfirmed: how long this lasts.
- A successful answer can hold the counters without any list, on a hub
  with paired devices as on one without: such an answer tells nothing of
  the children (see [Answers without a list](#answers-without-a-list)).
  `child_num` in the identity of the hub is no stand-in for the list (see
  [Child list and count](#child-list-and-count)).

Members of a camera or doorbell entry (placeholder values):

```json
{
  "device_id": "0123456789ABCDEF0123456789ABCDEF01234567",
  "parent_device_id": "89ABCDEF0123456789ABCDEF0123456789ABCDEF",
  "category": "camera",
  "device_type": "SMART.IPCAMERA",
  "device_model": "C420",
  "device_name": "C420 1.0",
  "alias": "Garden camera",
  "dev_name": "Tapo Smart Wire-Free Camera",
  "avatar": "camera c420",
  "hw_ver": "1.0",
  "sw_ver": "1.2.9 Build 20250310 rel.48211",
  "hw_id": "00112233445566778899AABBCCDDEEFF",
  "oem_id": "FFEEDDCCBBAA99887766554433221100",
  "mac": "00:00:5E:00:53:42",
  "ext_addr": "00005E0053420000",
  "short_addr": 0,
  "ipaddr": "192.0.2.41",
  "region": "EU",
  "status": "configured",
  "online": true,
  "updating": false,
  "firmware_status": "OK",
  "led_status": "on",
  "power": "BATTERY",
  "battery_percent": 64,
  "battery_charging": "NO",
  "battery_installed": 1,
  "battery_temperature": 12,
  "battery_voltage": 3985,
  "low_battery": false,
  "power_save_mode": "off",
  "power_save_status": "off",
  "anti_theft_status": 0,
  "rssi": -52,
  "subg_cam_rssi": 0,
  "subg_hub_rssi": 0,
  "uptime": 912345,
  "cam_uptime": 4310,
  "system_time": 1766239255,
  "onboarding_timestamp": 1751200000
}
```

| Member | Type | Meaning |
|---|---|---|
| `device_id` | string, 40 hex digits | Identifier of the child, the id the relay takes. It is the `dev_id` the child reports in its own identity (a C420 on firmware 1.2.14 behind an H200 on 1.2.23). |
| `parent_device_id` | string | `dev_id` of the hub. |
| `category` | string | `camera` for cameras and doorbells. |
| `device_type` | string | `SMART.IPCAMERA` or `SMART.TAPODOORBELL`. A doorbell can have either. |
| `device_model` | string | Model, without the hardware version. Tells a doorbell listed as `SMART.IPCAMERA`. |
| `device_name` | string | Model and hardware version. |
| `alias` | string | Name given in the Tapo app, in clear text. |
| `dev_name` | string | Commercial name of the product, such as `Tapo Smart Wire-Free Camera`, or `Tapo Smart Doorbell` for a D230 whatever its family. |
| `avatar` | string | Icon chosen in the app. |
| `hw_ver`, `sw_ver` | string | Hardware and firmware versions (named `hw_version` and `sw_version` in the child's own identity). |
| `hw_id`, `oem_id` | string | As on a camera. |
| `mac` | string | MAC address, upper case with *colons* (the camera's own identity uses dashes). |
| `ext_addr`, `short_addr` | string, integer | `ext_addr` is the MAC address of the child without separators, followed by `0000`; `short_addr` is `0` (every C420 and D230 seen). Unconfirmed: what the hub uses them for. |
| `ipaddr` | string | Address of the child on the private Wi-Fi network of the hub. This network is internal to the hub (a private range, 172.23.30.0/24 seen); the address is not reachable from the LAN. Shown here as a placeholder. |
| `region` | string | Market region. |
| `status` | string | `configured` once paired. |
| `online` | boolean | Whether the hub currently reaches the child. |
| `updating` | boolean | A firmware update is under way. |
| `firmware_status` | string | `OK` when idle. |
| `led_status` | string | Status LED, `on` or `off`. |
| `power` | string | `BATTERY`. |
| `battery_percent` | integer | Battery level, percent. |
| `battery_charging` | string | `NO` or a charging state. |
| `battery_installed` | integer | `1` when a battery is in place. |
| `battery_temperature` | integer | Battery temperature, °C. |
| `battery_voltage` | integer | Battery voltage, mV. |
| `low_battery` | boolean | Battery low. |
| `power_save_mode`, `power_save_status` | string | Power saving set and in effect. |
| `anti_theft_status` | integer | Anti-theft alarm state. |
| `rssi` | integer | Wi-Fi signal of the child on the hub network, dBm. |
| `subg_cam_rssi`, `subg_hub_rssi` | integer | Sub-GHz signal as received by the camera and by the hub; `0` when not measured. |
| `uptime`, `cam_uptime` | integer | Seconds since the hub link and since the camera started. Unconfirmed: which is which. |
| `system_time` | integer | Unix time of the child clock. |
| `onboarding_timestamp` | integer | Unix time of the pairing. |

A sensor or button entry uses the smart dialect members instead:
`type` (for example `SMART.TAPOSENSOR`), `model`, `nickname`
(Base64), `fw_ver`, `mac` without separators, `specs` (region), `region` (an
IANA zone name), `status` (`online` or `offline`), `rssi`, `signal_level`,
battery and measurement members. They are described in
[hub-children.md](hub-children.md).

### Child components: `getChildDeviceComponentList`

```json
{"method": "getChildDeviceComponentList", "params": {"childControl": {"start_index": 0}}}
```

Flat answer, paged like the child list:

```json
{
  "start_index": 0,
  "child_component_list": [
    {"device_id": "0123456789ABCDEF0123456789ABCDEF01234567",
     "component_list": [{"name": "battery", "version": 3}, {"name": "batCamSystem", "version": 1}]},
    {"device_id": "FEDCBA9876543210FEDCBA9876543210FEDCBA98",
     "component_list": [{"id": "device", "ver_code": 2}, {"id": "temperature", "ver_code": 1}]}
  ]
}
```

A camera child lists its components as `name` and `version`, like
`getAppComponentList`; a sensor child lists them as `id` and `ver_code`, like
the smart dialect. Some firmware now and then answers without the
`child_component_list` member at all.

Components found only on cameras paired with a hub: `batCamSystem`,
`batCamOsd`, `batCamP2p`, `batCamRelay`, `batCamPreRelay`, `batCamNodeRelay`,
`batCamRtsp`, `batCamStatistics`. A paired camera also lists `battery` and
`wakeUp`, and the feature components of a camera
(`detection`, `personDetection`, `lensMask`, `whiteLamp`, `nightVisionMode`,
`audio`, `video`, `record`, `playback`…). Unconfirmed: the role of each
`batCam…` component; none of them maps to a read known so far.

### Answers without a list

A camera hub may answer either read of its children successfully, with
`error_code` 0 at the top and for the method, but without the list itself.
Three shapes are known:

| Shape | Seen on |
|---|---|
| `{"start_index": 0, "sum": 0}`: the two counters, without the list member | Both reads of every H500 whose answer is known (firmware 1.3.12, 1.3.18 and 1.3.20), with cameras attached or none, but for one on 1.3.18 that listed its T100 sensor; one or both reads of an H200 without children on firmware 1.7.5 and 1.7.7 |
| An answer with neither the counters nor the list, believed to be `{}` | The component list of an H200 without children on firmware 1.7.7, now and then |
| `{"start_index": 0, "sum": 0, "child_device_list": []}`, and the same with `child_component_list` | Unconfirmed as an answer of a device: no recorded exchange shows it, and every recorded exchange with an H500 that listed no device shows the first shape instead |

The first two shapes do not tell that the hub has no children: an H500
answers the first one with nothing attached and with cameras attached, at
every read, whatever its `child_num` says (see [H500](#h500)). A client
therefore holds to these rules:

- A paged answer (one with `start_index` and `sum`) whose list member is
  missing ends the list without another page being asked, whatever `sum`
  says: one request is sent, with `sum` 0 as with `sum` 3. The list member
  is the member that holds a list (`child_device_list` for the child list,
  `child_component_list` for the components).
- An answer without its list is no list read in full: no child is added or
  removed, and the children already known are kept as they are. The next
  answer that carries the list brings the children in line.
- A list member that is present and empty, with `sum` 0, is a complete
  empty list: the known children are missed by a list read in full, and are
  removed after as many such lists as the client waits for.
- A hub whose two reads both come without their list connects without
  error, with no children.
- A missing member is read as no entries wherever the list or the
  components are walked; it never fails a read.

Integration: a page without its list member ends the list
as incomplete, after one request (`TapoKasaProtocol._async_pages` in
`custom_components/tapo_kasa/client/protocol.py`), and
`TapoKasaDevice.async_read_children` in
`custom_components/tapo_kasa/client/device.py` adds and removes children
only from a child list read in full, which a present and empty list is: a
child missing from 3 such lists in a row (`CHILD_REMOVAL_LISTS`) is
removed. The component list counts too: while its latest answer, at this
refresh or at an earlier one within the hold of the read, came without any
list to read, and a listed child still waits for its components, no child
is added or removed, which is logged at debug level ("Component list of the
children answered without the list, so the children are kept as they are",
`_async_read_components`). A component read that fails, or a component list
that leaves a child out, does not hold the children back: the child is
taken without components and asked for again later. The first connection
of a hub that answers both reads without their list succeeds, with no
child. A connection knows only the children of the lists it read in full:
until a child list is read in full on it, a device that an earlier run
registered from the child list keeps its registry device, with no
coordinator and the entities of the hub unavailable (see
[One device per product](#one-device-per-product)).

### Child list and count

`child_num`, in the identity of a hub, is a count the hub keeps; `sum`, in
each child read, is the number of entries of that list. The two disagree
both ways:

| Hub, firmware | `child_num` | `getChildDeviceList` |
|---|---|---|
| H500, 1.3.12, 1.3.18 and 1.3.20 | 0 with nothing attached, otherwise 1, 2 and 6, each time the number of cameras attached | No list member |
| H500 EU, 1.3.18 | 3, with three cameras recording on it | 1 entry, a T100 motion sensor (`subg.trigger.motion-sensor`) |
| H200 EU, 1.3.2 | 0 | 1 entry, a sub-GHz button (`subg.trigger.button`) |
| H200 US, 1.3.6 | 0 | 5 entries, all sub-GHz (`subg.trigger.button`, `subg.trigger.contact-sensor`, `subg.trigger.temp-hmdt-sensor`) |
| H200 EU, 1.3.6 | 1 | 1 entry, a D230 doorbell (`category` `camera`) |

`child_num` leaves the sub-GHz devices out: an H500 on firmware 1.3.18
reported 3 with three cameras recording on it while its child list held a
T100 motion sensor. Unconfirmed: it counts the cameras and doorbells
attached to the hub, which these hubs suggest and the maker never stated;
on an H500, the device list of the maker's cloud names every camera of the
hub, as many as `child_num`. A client never compares
`child_num` with `sum` or with the list, and never takes it for the number
of children: a list holding fewer entries than `child_num` is not
incomplete for that, and an empty list is neither believed nor doubted
because of it.

Integration: `child_num` is read nowhere; no rule compares
it with the lists and no mismatch is reported.

### Malformed entries

In every child list whose member types are known, the members of an entry
that tell what the device is and whether the hub reaches it are texts, but
for the boolean `online` of a camera: `device_id` (40 hexadecimal digits),
`category`, `alias`, `device_model`, `device_type`, `hw_ver`, `sw_ver`,
`mac`, `status` and `power` in a camera or doorbell entry, and `type`,
`model`, `nickname`, `fw_ver`, `hw_ver`, `mac` and `status` in a sub-GHz
entry. `alias`, `category`, `device_model`, `device_type` and `mac` are
texts in an entry of the cameras listed apart too (see
[Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)).
Unconfirmed: that a hub ever sends one of these members with a value of
another type, as a faulty firmware or a damaged answer would. A client
reads each entry on its own, so that one entry it cannot read costs that
device for that list, never the list or the hub, and never shows a value of
the wrong type as the state of the device.

Integration, in
`custom_components/tapo_kasa/client/device.py`, for the child list and the
list of cameras listed apart alike:

- An entry whose `device_id` is not a text of 1 to 64 hexadecimal digits
  (`_CHILD_ID`) is left out of the list and logged once at warning level
  without the identifier ("Device listed by a hub left out, its identifier
  is malformed", `_child_id`). An entry whose `device_id` is
  no text (a number, `null` or no member at all) also leaves its list not
  read in full, as an entry that names no device, and so does an element
  of the list that is not an object, which is dropped without a warning,
  and an entry that names a device an earlier entry of the list named,
  which is dropped too, the first entry of the device standing for it.
  Both lists gather their entries this way, through one helper
  (`collect_entries` in `custom_components/tapo_kasa/client/models.py`).
  A list read but not in full is logged at debug level ("List of <method>
  left incomplete by the device"), for both lists by one helper of the
  request layer (`answered_list` in
  `custom_components/tapo_kasa/client/protocol.py`, whose logger is
  `custom_components.tapo_kasa.client.protocol`; see
  [requests.md](../protocols/requests.md#lists), and `general_list` under
  [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)).
- An entry is malformed when one of the members of `_ENTRY_TYPES` holds a
  value of another type: `alias`, `category`, `device_alias`,
  `device_model`, `device_type`, `fw_ver`, `hw_ver`, `hw_version`, `mac`,
  `model`, `nickname`, `power`, `status`, `sw_ver`, `sw_version` and `type`
  must be texts, and `online` a boolean. A member whose value is `null`
  counts as missing, not as malformed. A malformed entry is logged once at
  warning level with the name of the member, never its value, which may
  hold an identifier ("Entry of a paired device skipped, its member
  <member> is malformed", `_usable`).
- A malformed entry is skipped for that list (`_relist`): the device keeps
  the entry, the name, model and versions and the reach it had, its
  firmware is not taken as changed, and it is not counted missing, since
  the list holds it. A device the integration does not know yet is not
  added from a malformed entry.
- At the third list in a row that gave a device a malformed entry (the
  count of complete lists without a device after which the hub lets it go,
  `CHILD_REMOVAL_LISTS`), a sub-GHz device or a camera listed apart, whose
  state comes from its entry alone, goes out of reach and its entities are
  unavailable, rather than show stale readings; it is not removed, since
  the list still holds it. A camera or doorbell relayed to keeps the reach
  its last well-formed entry gave, online or offline, whatever the number
  of malformed entries. The next well-formed entry brings the device back,
  within reach as that entry tells; a camera listed apart is always within
  reach then. A sub-GHz device or a camera listed apart, whose identity
  comes from its entry, takes the entry it is given then, with the name,
  model and versions that entry tells, whatever entry it had before the
  malformed ones.
- The diagnostics of the hub list under `skipped`, by category and model
  only, the entries of the latest lists read in full that the integration
  does not take: those of a category or family left to the hub, those whose
  identifier is malformed, and those of the devices whose latest entry was
  skipped as malformed (`custom_components/tapo_kasa/diagnostics.py`).

<a id="wi-fi-cameras-stored-on-the-hub-getgeneraldevicelist"></a>

### Cameras listed apart: `getGeneralDeviceList`

A camera hub can list cameras and doorbells apart from its child list, with
a read of its own (component `generalCameraManage`):

- An H200 from firmware 1.6 lists there the Wi-Fi cameras and doorbells,
  mains-powered or on battery, that keep their recordings on its card (a
  C210, a C410, a C460 and two C425 were seen). Unconfirmed: that a battery
  doorbell is listed there as well, as a D235 on battery is believed to be.
  Such a camera is not a child of the hub and does not appear in
  `getChildDeviceList`. It keeps its own address on the LAN and is reached
  directly while it is on the home Wi-Fi (three C425, a C410 and a C460
  seen). The battery cameras are off the network most of the time, and the
  C410 and C460 take the control login but never open their RTSP port (554).
- An H500 lists there every camera and doorbell attached to it, none of
  which its child list was seen to hold (see [H500](#h500)). They keep
  their own address on the LAN too (C260 and C530WS seen). Unconfirmed on
  other firmware: the facts of this section that concern the list of an
  H500, seen on 1.3.20 only, with two TD21 doorbells and later a wired
  dual-lens C575D. One hub on 1.3.18 refused the read as a method it does
  not support (`-40106`), to a request whose parameters are not known,
  while it answered its child lists.

One C410 on firmware 1.2.1, attached to an H200 on 1.7.7, refused the
password of the TP-Link account at its own login, even after a factory reset,
while the hub, a D230 and a C216 of the same home took it. Unconfirmed: why,
and whether the hub has a part in it.

```json
{"method": "getGeneralDeviceList", "params": {"general_camera_manage": {"paired_general_device_list": {}}}}
```

```json
{
  "general_camera_manage": {
    "paired_general_device_list": [
      {"device_id": "0123456789ABCDEF0123456789ABCDEF01234567",
       "parent_device_id": "89ABCDEF0123456789ABCDEF0123456789ABCDEF",
       "category": "camera", "device_type": "SMART.IPCAMERA",
       "device_model": "C210", "alias": "Porch camera", "mac": "00-00-5E-00-53-43",
       "ai_camera_support": 1, "ai_hub_support": true, "ai_enhance": false, "AI_enhance_enabled": false,
       "hub_storage_enabled": true, "plan_24h_record": false,
       "network_mode": "wifi", "backup_wifi": "", "wifi_backup_enabled": false}
    ],
    "current_bound": 1,
    "max_bound": 4,
    "cur_24h_record_dev": 0,
    "max_24h_record_dev": 4
  }
}
```

An H500 answers each camera with these 16 members, none of which is a
battery level. An H200 answers its cameras with the same names: one on
firmware 1.6.5 answered two C425 with 14 of them, `ai_camera_support`,
`ai_hub_support`, `alias`, `backup_wifi`, `category`, `device_id`,
`device_model`, `device_type`, `hub_storage_enabled`, `mac`,
`network_mode`, `parent_device_id`, `plan_24h_record` and
`wifi_backup_enabled`, without `ai_enhance` and `AI_enhance_enabled`, and
wrote `mac` as 12 hexadecimal digits without separators (`00005E005343`).
Unconfirmed: whether an H200 sends `ai_enhance` and `AI_enhance_enabled`
for other cameras or on other firmware.

| Member | Meaning |
|---|---|
| `paired_general_device_list[].device_id` | Identifier of the camera, the `child_device_id` of the recording searches. |
| `paired_general_device_list[].parent_device_id` | `dev_id` of the hub. |
| `paired_general_device_list[].alias`, `device_model`, `device_type`, `category`, `mac` | Name given in the Tapo app, model, family (`SMART.IPCAMERA`, `SMART.TAPODOORBELL`), category and MAC address of the camera. |
| `paired_general_device_list[].ai_camera_support` | An integer (15 seen for a C425). Unconfirmed: believed to be a bit mask of the smart detections the camera offers (1 person, 2 pet, 4 vehicle, 8 face). |
| `paired_general_device_list[].ai_hub_support`, `ai_enhance`, `AI_enhance_enabled` | Unconfirmed: believed to tell whether the hub runs smart detections for the camera, and whether the AI enhancement of the hub (component `AIEnhance`) is offered and on for it. |
| `paired_general_device_list[].hub_storage_enabled` | Whether the camera records on the hub. |
| `paired_general_device_list[].plan_24h_record` | Whether the camera records continuously on the hub. |
| `paired_general_device_list[].network_mode`, `backup_wifi`, `wifi_backup_enabled` | `network_mode` and `backup_wifi` are texts (`network_mode` `wireless` seen on an H200; `backup_wifi` empty, `auto` or the name of a network), `wifi_backup_enabled` a boolean. Unconfirmed: the value `NONE` of `network_mode`, and the meaning of the three members, believed to describe how the camera reaches the hub and its [Wi-Fi Backup](#wi-fi-backup-and-storage-of-a-camera-listed-apart). |
| `current_bound`, `max_bound` | Cameras bound to the hub storage, and their maximum (4). |
| `cur_24h_record_dev`, `max_24h_record_dev` | Cameras recording continuously on the hub, and their maximum (4). |

- An H200 on firmware 1.6.5 leaves the list member out when no camera is
  bound, next to its counters: an answer whose section leaves the list out
  is an empty list, not an error.
- An H500 does not check the name of the section asked inside
  `general_camera_manage`: nine other names were accepted (`error_code` 0),
  and one of them answered the same object as `paired_general_device_list`.
- An H200 on firmware 1.6 to 1.7 can hold cameras in both lists, each in
  its own: two C420 battery cameras were in its child list while a C210
  Wi-Fi camera of the same hub was only in this one. On other H200 hubs,
  C410 and C460 class battery cameras recording to the hub were no
  children at all (child list `sum` 0, `controlChild` refused with
  `-50021`) and came only from this list. Unconfirmed: which models land in
  which list. An H500 on firmware 1.3.18 with three cameras recording on it
  listed none of them in its child list, which held its T100 sensor alone.
  Unconfirmed: whether an H500 can hold cameras in its child list.
- A camera listed here and absent from `getChildDeviceList` (or the
  reverse) is not gone: each read lists its own kind of camera.
- The device list of the maker's cloud names every camera of such a hub,
  with its identifier and MAC address. Relaying `getChildDeviceList` to the
  hub through the cloud failed with `-20571`.
- The recordings are searched through the hub with `child_device_id`, by
  pages of 100 (see
  [cameras/storage-and-recordings.md](cameras/storage-and-recordings.md#wi-fi-cameras-stored-on-an-h200)),
  and downloaded from the media service of the hub (see
  [media.md](../protocols/media.md#recordings-stored-on-a-camera-hub)).
  On an H500 the searches name the camera inline, with `child_device_id`
  and `child_device_mac` (see [H500](#h500)).
- The cameras that can store on a hub list the `hubManage` component
  (C101, C210, C325WB, C460, TD21).
- `alias`, `backup_wifi`, `category`, `device_id`, `device_model`,
  `device_type`, `mac`, `network_mode` and `parent_device_id` are texts,
  `ai_camera_support` an integer, `hub_storage_enabled`, `plan_24h_record`
  and `wifi_backup_enabled` booleans. On an H200 on firmware 1.6.5,
  `ai_hub_support` is an integer (`0` seen) and the four counters are
  integers. Unconfirmed: the types of `ai_hub_support` on an H500 and of
  `ai_enhance` and `AI_enhance_enabled`, whether the read exists on an H200
  below 1.6, and whether an H500 keeps the counters; the answer of a hub
  with cameras bound, on each of those firmware, would confirm them.

#### Wi-Fi Backup and storage of a camera listed apart

TP-Link states the following of these cameras:

- **Wi-Fi Backup:** the hub acts as a Wi-Fi access point, and the camera joins
  the hub or the router, whichever has the stronger signal. The sub-GHz
  cameras and doorbells of the child list have no such backup.
- **Storage:** the owner of a camera with a card slot, such as the C425,
  chooses in the Tapo app between the storage of the hub and the card of the
  camera. Changing it deletes nothing. The camera records on its own card
  while the hub is out of reach.

Unconfirmed: whether a camera that joined the access point of the hub leaves
its address on the LAN. Its own entry would then be unavailable, and its
announcements and detections lost, although the camera works; a look at the
address of such a camera in the router would tell.

Integration, **Partially implemented**: the cameras and
doorbells of the list are devices of Home Assistant with three settings
each, owned by the entry of the hub or by the own entry of the camera (see
[One device per product](#one-device-per-product)), and the recordings the
hub keeps for them are not offered.

- Read: a hub of the camera dialect that lists `generalCameraManage` sends
  the read after its child list and before the component list of its
  children, at every refresh, as a slow read of the hub (cut short after
  `SLOW_READ_TIMEOUT`, 4 seconds, in `custom_components/tapo_kasa/client/const.py`,
  and given way to its state poll), with the parameters above
  (`GENERAL_CAMERAS` in `custom_components/tapo_kasa/client/catalog.py`).
  A read whose turn did not come in time is no list and stays due. Refused
  credentials, and suspended logins, fail the refresh of the hub as any of
  its reads would.
- Refusal for good: a hub that refuses the read as a request it does not
  know, a method it does not have or parameters it does not take
  (`TapoKasaMethodError` or `TapoKasaInvalidParamsError`, whatever the code:
  `METHOD_CODES` and `INVALID_PARAMS_CODES` of
  [requests.md](../protocols/requests.md#classification-of-codes)), in the
  answer of the method or at the top of the answer of the
  `multipleRequest` that carries it, at any read before it answered the
  list since the connection was made, or since a read of its identity last
  reported another firmware, is taken not to have the list
  (`_general_refused` in `custom_components/tapo_kasa/client/device.py`).
  The refusal may come at the first read of the connection or at a later
  one, as at the refresh that follows a read that timed out at the setup
  of the entry and was held back. A code at the top of the answer of the
  batch that the transport reads as a lost session (`RETRYABLE_CODES` of
  [requests.md](../protocols/requests.md#where-a-code-is-read), such as
  `-40210`, which `INVALID_PARAMS_CODES` holds too, or `-1001`) is no
  refusal for good: the read is sent again on a new session, and a read
  that keeps getting it fails as a lost session, held back as the other
  failures below. After a refusal for good, the read is not sent again
  until a new connection to the hub (the setup of the entry, a reload, a
  restart of Home Assistant; a new firmware of the hub reloads the entry)
  or until a read of the identity of the hub reports another firmware,
  which clears the refusal on the same connection (the `info` setter): the
  list is then asked again within that refresh, before the reload that
  such a firmware brings outside the setup of the entry. The components of
  a hub are read only when it connects, and its refreshes keep them as
  they were (`_renewed`), so that no change of its components is seen on a
  connection, and none clears the refusal. It is not held back meanwhile:
  no hold is counted, and the diagnostics show no
  `general_cameras` entry under `backoff`, but `refused` true under
  `hub.general_list`. The refusal is logged once at debug level ("Cameras
  listed apart not read (<reason>): the hub does not have the list, asked
  again at the next connection"), never as a warning, since it tells
  nothing wrong with the hub. No camera listed apart is added meanwhile,
  the cameras the client knew of that hub go out of reach without being
  counted missing, and the latest list leaves the snapshot of the hub.
  After a new connection to a hub that refuses the list for good, a camera
  the entry recorded as listed apart keeps its registry device, with the
  entities of the hub unavailable and no coordinator, until the user deletes
  it (see [One device per product](#one-device-per-product));
  a later connection on which the hub answers the list in full brings it
  back under the same registry device when the list holds it, and
  otherwise lets it go after 3 complete lists without it. One H500 on
  firmware 1.3.18 refused the read this way, with `-40106`. Unconfirmed:
  whether it refuses the request the integration sends, since the
  parameters of the one it refused are not known.
- Other failures: a read that fails for any other reason (a refusal with
  another code, a method or parameters refusal after the hub answered the
  list since the connection, a lost session, an answer cut at the time
  limit, a lost connection, an answer that cannot be decoded, and an
  answer `general_list` cannot use, see below) is no list either, and is
  held back as any refused read of the hub: 30 seconds times the failures
  in a row (`_BACKOFF`), then, once 10 failures in a row (`_MAX_FAILURES`)
  gave it up, 1 hour doubled at each further failure, at most a day, the
  latest list leaving the snapshot at that point. The diagnostics show the
  hold as a `general_cameras` entry under `backoff`, with `refused` false
  under `hub.general_list`. Each such failure is logged at debug level
  ("Cameras listed apart not read (<reason>): asked again in <seconds>
  seconds"), never as a warning, since the hub may answer it at a later
  read. An answer ends the hold. A new connection to the hub asks again at
  once, and so does a refresh whose read of the identity of the hub
  reports another firmware, which ends the hold (the `info` setter).
  Meanwhile none of these cameras is added or removed, and only the count
  of the lists of these cameras not read in full grows. On a connection on
  which the hub answered the list in full before, those the hub listed
  keep their entry, their reach, their device and their entities, which
  show what the hub last listed. On a connection on which the hub has not
  answered the list in full yet, as after a restart whose reads of the
  list all failed so far, a camera the entry recorded as listed apart
  keeps its registry device, with the entities of the hub unavailable and
  no coordinator, until the hub answers the list in full or the user
  deletes it (see
  [One device per product](#one-device-per-product)). An answer of the
  list that is not read in full leaves it so as well, since cameras are
  adopted only from a list read in full: one with an element that is not
  an object, a `device_id` that is no text, a device listed twice, or more
  than 256 elements (see List below). The list read in full then brings
  it back under the same registry device when it holds it, and otherwise
  lets it go after 3 complete lists without it.
- Telling the two apart: the diagnostics of the hub entry tell a refusal
  for good (`refused` true under `hub.general_list`, no `general_cameras`
  entry under `backoff`) from a read that is only held back (`refused`
  false, a `general_cameras` entry under `backoff`) at any time. The debug
  line of a refusal for good is logged when the hub refuses, and not again
  while the refusal lasts, since the read is not sent: debug logging turned
  on afterwards shows it only once the entry is reloaded, which connects
  to the hub again.
- List: `general_list` in `custom_components/tapo_kasa/client/catalog.py`
  reads the answer. One without the `general_camera_manage` object, or
  whose list member is no list, is no list and counts as a failed read
  (`TapoKasaResponseError`), held back as above: it is not asked again
  before the hold has passed. A section without the list member is an
  empty list read in full. Its entries are gathered as those of the child
  list are (`collect_entries` in
  `custom_components/tapo_kasa/client/models.py`), from the first 256
  elements (`MAX_CHILDREN`), the elements beyond them being left unread:
  the first of two entries with one `device_id` stands for the device, the
  later one being dropped. An object whose `device_id` is no text (a
  number, `null` or no member at all) is kept as an entry of its own,
  which the client leaves out and logs once at warning level as a
  malformed identifier, as in the child list; an element that is not an
  object is dropped without a warning. The list is read in full only when
  it has at most 256 elements and each of them is an object that names a
  device of its own by a text; a list read but not in full is logged at
  debug level ("List of getGeneralDeviceList left incomplete by the
  device") by the helper that logs an incomplete child list
  (`answered_list` in `custom_components/tapo_kasa/client/protocol.py`,
  logger `custom_components.tapo_kasa.client.protocol`). An entry whose
  `device_id` is a text of another form than 1 to 64 hexadecimal digits is
  left out and logged once at warning level, and an entry that cannot be
  read is skipped, as in the child list (see
  [Malformed entries](#malformed-entries)).
- Devices: the kind follows the family (`device_type`, case ignored) and the
  model (`device_model`) as for a camera reached directly (`_camera_kind` in
  `custom_components/tapo_kasa/client/device.py`, through `device_kind` in
  the camera dialect): a family that ends in `HUB` is left to the hub and
  logged once ("Device of family %s listed apart by a hub left to the hub");
  a family that contains `DOORBELL` (`SMART.TAPODOORBELL`) or the model of a
  doorbell gives a doorbell; any other entry, one without a family included,
  gives a camera. Such a device (`general` of `TapoKasaDevice`) has the name
  `alias`, the model `device_model`, the MAC address `mac`, its category, no
  components and no firmware or hardware version. It sends nothing, since
  the hub relays nothing to it: its refresh returns the entry the hub lists
  it with (`GENERAL_ENTRY`, never sent to the device), and a write or a
  native request to it fails at once with `TapoKasaMethodError`, without
  traffic. It is within reach as long as the hub lists it and has not
  refused the list for good, its entry being taken to tell nothing of its
  reach, which is unconfirmed, unless the hub listed it with a malformed
  entry 3 times in a row (see [Malformed entries](#malformed-entries)); its
  coordinator publishes each entry after every refresh of the hub and has a
  refresh interval of 600 seconds (`BATTERY_UPDATE_INTERVAL`).
- Changes: new cameras are adopted only from a list read in full, as many
  as the hub may still pair within `MAX_CHILDREN`; a camera missing from 3
  lists read in full in a row is let go: its device stays, without the
  link to the hub and its three entities (see
  [Device registry](#device-registry)); each list keeps its own counts,
  apart from those of the child list. A camera a hub lists in both lists is
  driven once, as a child relayed to; a camera listed apart that a child
  list read in full adopts is replaced at once by the device relayed to,
  under the same identifiers ("Setting %s up again, which %s now lists
  another way" in the log of `custom_components/tapo_kasa/hub.py`).
  The entry keeps a record of the cameras and doorbells of both lists in
  the storage of Home Assistant (`tapo_kasa.<entry id>`): the `device_id`,
  the identifier its registry device is known by, and the list it comes
  from, with the identifiers whose entities are still to be sorted out after
  a device changed hands (see
  [Record of a hub](../integration/architecture.md#record-of-a-hub)). A
  camera listed apart that the hub stopped listing while Home Assistant was
  stopped is let go after 3 complete lists of these cameras, whatever the
  child list, which an H500 may answer without any list; until then the
  step made at the child list spares them, and a hub that keeps failing
  the read of these cameras, or refused it for good, never lets them go.
  The record tells which cameras these are; one that was lost is made up for
  by the three binary sensors below, which only this list feeds and which
  tell a camera listed apart in the entity registry, disabled or not.
  The record is read before the first refresh of the hub, brought in line
  each time the entry brings its devices in line with the hub, written only
  when it changed, and removed with the entry.
- Entities: three binary sensors per camera, diagnostic and disabled by
  default, since their meaning and spelling are unconfirmed: **Recording to
  hub storage** (`hub_recording`, member `hub_storage_enabled`),
  **Continuous recording** (`continuous_recording`, member
  `plan_24h_record`) and **Backup Wi-Fi** (`backup_wifi`, member
  `wifi_backup_enabled`), each on for a JSON `true` or `"on"`, off for
  `false` or `"off"`, and without state for any other value (`_setting` in
  `custom_components/tapo_kasa/binary_sensor.py`). No still, stream,
  recording, setting or event: they would go to the camera itself, which
  its own entry reaches (see [One device per product](#one-device-per-product)).
- A camera or doorbell of this list that has a config entry of its own keeps
  these three sensors, fed by the hub, on the one device both entries share:
  no read of the camera itself gives them.
- The hub gives no network address of these cameras: the integration looks
  for them on the network and offers to set them up on their own (see
  [Cameras found on the network](#cameras-found-on-the-network)).

### Pairing and unpairing

| Method | Parameters | Purpose |
|---|---|---|
| `getSupportChildDeviceCategory` | `{"childControl": {}}` | Categories of children the hub accepts: `device_category_list`, a list of `{"category"}`. An H500 (1.3.18) answered `ipcamera`, `subg.plugswitch` and `subg.trigger`, where the smart hubs answer `subg.trv`, `subg.trigger` and `subg.plugswitch`. |
| `startScanChildDevice` | `{"childControl": {"category": [<categories>]}}` | Start looking for children in pairing mode. |
| `getScanChildDeviceList` | `{"childControl": {"category": [<categories>]}}` | Children found by the scan, polled until the scan ends. |
| `addScanChildDeviceList` | `{"childControl": {"child_device_list": [<entries found>]}}` | Pair the children found. |
| `removeChildDeviceList` | `{"childControl": {"child_device_list": [{"device_id": "<child id>"}]}}` | Unpair children. |

The integration sends the scan requests the categories
`getSupportChildDeviceCategory` answers, in its order, with `ipcamera`
rewritten `camera` and each category kept once where it first appears
(`scan_categories`), and pairs with `addScanChildDeviceList` holding the
entries found alone. Unconfirmed, as none of these exchanges was captured on
a camera hub: the categories the scan requests expect (`camera`, as the
integration sends them, or `ipcamera` as answered), and the answer of the
scan, believed to be
`{"child_device_list": [{"device_id": "<40 hex digits>", "category": "camera", "device_model": "C420", "name": "<Base64>"}], "scan_wait_time": 55, "scan_status": "scanning"}`,
where `scan_wait_time` would be the seconds the hub keeps scanning and an
empty list would mean that nothing in pairing mode was found; the requests
of the Tapo app during a pairing would confirm them. The smart-dialect pairing of the same accessories is in
[hubs.md](hubs.md#pairing-and-unpairing).

### Limits

- Child lists are paged by 10.
- `child_num` in the identity leaves the sub-GHz devices out, and a client
  never takes it for the length of the child list (see
  [Child list and count](#child-list-and-count)). Unconfirmed: it counts
  cameras and doorbells only.
- The child component list may be missing from an answer, and an H500
  answers both lists without any list member whatever cameras are
  attached; the only entries seen in its child list are sub-GHz devices
  (see [Answers without a list](#answers-without-a-list)). Unconfirmed: the
  child list comes without its list member while a child is being paired.
- One H500 on firmware 1.3.24 refused a second media session for the same
  camera with the HTTP status 503 while one of its recordings was being
  downloaded, and the download went on. One H500 on firmware 1.3.20 gave the
  same status five times for the recordings of a C575D, while it sent one of a
  TD21. Unconfirmed: what this status means, whether an H200 has it, and
  whether the limit holds for the whole hub or per camera, which would fit
  both cases; two recordings of two cameras asked at once would tell. The
  integration keeps a media session for each camera it reaches through a hub,
  so two cameras can have one each at once (see
  [media.md](../protocols/media.md#recordings-stored-on-a-camera-hub)).
- A search of the days with recordings over a long span keeps an H200 busy:
  it gives up after about 10 s, then answers every search with an empty
  result for about a minute (see
  [Days with recordings](../protocols/media.md#days-with-recordings)). Any
  client can cause it for the others.
- An H200 stores the recordings of at most 4 Wi-Fi cameras (`max_bound`),
  4 of them recording continuously (`max_24h_record_dev`).
- A client keeps at most 256 devices of a hub, its children and the
  cameras it lists apart together (`MAX_CHILDREN` in
  `custom_components/tapo_kasa/client/const.py`): a list longer than that is
  read no further and taken as incomplete.
- Unconfirmed: the maximum number of children of each kind; the product
  documentation states it per model.

## Reaching a paired camera or doorbell

### Child relay

A request for a child travels inside a request to the hub. The hub takes a
`multipleRequest` batch whose single entry is `controlChild`:

```json
{
  "method": "multipleRequest",
  "params": {
    "requests": [
      {
        "method": "controlChild",
        "params": {
          "childControl": {
            "device_id": "0123456789ABCDEF0123456789ABCDEF01234567",
            "request_data": {
              "method": "multipleRequest",
              "params": {"requests": [
                {"method": "getDeviceInfo", "params": {"device_info": {"name": ["basic_info"]}}},
                {"method": "getLensMaskConfig", "params": {"lens_mask": {"name": ["lens_mask_info"]}}}
              ]}
            }
          }
        }
      }
    ]
  }
}
```

The answer of the child sits in `result.responses[0].result.response_data`:

```json
{
  "error_code": 0,
  "result": {"responses": [{
    "method": "controlChild",
    "error_code": 0,
    "result": {"response_data": {
      "error_code": 0,
      "result": {"responses": [
        {"method": "getDeviceInfo", "result": {"device_info": {"basic_info": {"…": "…"}}}, "error_code": 0},
        {"method": "getLensMaskConfig", "result": {"lens_mask": {"lens_mask_info": {"enabled": "off"}}}, "error_code": 0}
      ]}
    }}
  }]}
}
```

- `device_id` is the 40-digit identifier of the child list.
- `request_data` is any request the child takes: a single method, a batch,
  or a native verb (`get`, `set`, `do`). A relayed request always carries a
  `params` member, `null` when it has none.
- Errors come at three levels: the hub's own `error_code` (session, login),
  the `error_code` of the `controlChild` entry (the hub could not relay, for
  example because the child is out of reach), and the codes inside
  `response_data` (the child refused a method). A relay failure is the
  failure of every method it carried; it says nothing about the session with
  the hub. Unconfirmed: the code the hub answers for a child out of reach.
- A camera reached directly may answer a native request without any code
  when it succeeds, and the integration takes such a whole answer as a
  success (`bare_success`). An answer a hub relays, and each answer of a
  batch, must carry its code: one without `error_code` or `err_code` cannot
  be read (`TapoKasaResponseError`, `_code` in
  `custom_components/tapo_kasa/client/protocol.py`). Unconfirmed: whether a
  camera paired with an H200 leaves out `error_code` in its relayed native
  answers; a relayed `get` read would confirm it.
- When an H200 refuses to relay, the `result` of the `controlChild` entry
  carries `err_code` in place of `response_data` (`-50021` for a child
  model the hub does not relay). The integration reads `err_code` as the
  code of the relay, which wins over a success code at the top of
  the element (`_relay_code` in
  `custom_components/tapo_kasa/client/protocol.py`): `-50021` and `±40210`
  make the method refused for that child, `-1301` and `40108` a failure of
  the child, and `-40109` a request sent again once after a pause.
- The relay of the smart dialect (`control_child`) is not a method of a
  camera hub. Unconfirmed: an H200 refuses it with `-40106` (method not
  supported), the code an H500 on firmware 1.3.18 answers to the
  smart-dialect read `get_child_device_list`; the answer to such a request
  would confirm the code.
- Relayed requests share the session of the hub: they are not stamped with
  their own request time or terminal identifier.
- Unconfirmed: an H500 on firmware 1.3.20 answers `-50021` to a
  `controlChild` aimed at a camera it lists apart, for every method, while
  on 1.3.18 such a relay may work with a `device_id` known from
  elsewhere. Its recording searches name the camera inline instead,
  inside the module of the method, with `child_device_id` (its `device_id`) and
  `child_device_mac` (seen for `searchVideoWithUTC` and
  `searchDateWithVideo`). The integration relays nothing to the cameras a
  hub lists apart (see
  [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)).

The general rules of relays are in [requests.md](../protocols/requests.md).

### Identifiers and addresses of a child

| Identifier | Where | Use |
|---|---|---|
| `device_id` (40 hex digits) | Child list, with the value of `dev_id` in the child identity | Relay (`controlChild`), media service (`deviceId`), and the match with a config entry of the same product |
| `parent_device_id` | Child list and child identity | `dev_id` of the hub |
| `mac` | Child list (colons), child identity (dashes) | The one of the child list: identifier and connection of the registry device, start of the unique ids of its entities, and the match with a config entry of the same product (see [Device registry](#device-registry)); the child is not reachable at an address of its own |
| `ipaddr` | Child list | Address on the private network of the hub; not reachable from the LAN |

A paired camera on the private Wi-Fi of its hub (C420, D230) has no address on
the LAN: every request goes to the hub.
A camera a hub lists apart from its child list keeps its own address on the
LAN and is reached there, as a camera of its own (see
[Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)).

### What a child answers through the hub

The identity of a paired camera (`getDeviceInfo` relayed) adds the members of
its parent link to the members of a camera:

```json
{"device_info": {"basic_info": {
  "device_type": "SMART.IPCAMERA", "device_model": "C420", "device_name": "C420 1.0",
  "device_alias": "Garden camera", "hw_version": "1.0", "sw_version": "1.2.9 Build 20250310 rel.48211",
  "mac": "00-00-5E-00-53-42", "dev_id": "0123456789ABCDEF0123456789ABCDEF01234567",
  "parent_device_id": "89ABCDEF0123456789ABCDEF0123456789ABCDEF", "parent_link_type": "ethernet",
  "status": "configured", "online": true, "updating": false, "firmware_status": "OK",
  "camera_switch": "on", "led_status": "on", "resolution": "2560*1440", "rssi": -52,
  "system_time": 1766239255, "last_activity_timestamp": 1766239201, "anti_theft_status": 0,
  "power": "BATTERY", "battery_percent": 64, "battery_charging": "NO",
  "battery_overheated": false, "low_battery": false, "power_save_mode": "off"
}}}
```

`parent_link_type` is how the hub reaches the LAN; `rssi` the signal of the
child on the hub network (dBm); `camera_switch` whether the camera is on;
`resolution` its video resolution; `last_activity_timestamp` the Unix time of
its last event. Unconfirmed: the meaning of `a_type` and `c_opt`, which some
children also report.

What is available through the hub and what is not:

| Area | Through the hub | Notes |
|---|---|---|
| Identity, components | Yes | Components come from the hub's component list, not from a relayed `getAppComponentList`. |
| Time zone, clock | Yes | Same shapes as a camera. |
| Firmware state and offer | Yes | The Tapo app updates these cameras; one C420 stayed on 1.3.1 while the app, which had offered 1.4.2, said it was up to date. Unconfirmed: that a paired camera installs firmware on a relayed `startFirmwareUpgrade` or `do` request. |
| LED, privacy mode, notifications, record plan, audio, video | Yes | Same shapes as a camera. |
| Detections (motion, person, vehicle, pet) | Yes | The motion detection switch is written with its sensitivity in the same request. |
| Image settings (flip, night vision, light frequency, lens distortion correction, spotlight) | Yes, one field per read | Each image read answers only the field it is named after: `getRotationStatus` → `{"image": {"switch": {"flip_type": "off"}}}`, `getNightVisionModeConfig` → `{"image": {"switch": {"night_vision_mode": "wtl_night_vision"}}}`, `getLdc` → `{"image": {"switch": {"ldc": "off"}}}`, `getLightFrequencyInfo` → `{"image": {"common": {"light_freq_mode": "50"}}}`, `getWhitelampConfig` → `{"image": {"switch": {"wtl_force_time": "300", "wtl_intensity_level": "5"}}}`. |
| Alarm | Yes, flat | `getAlarmConfig` `{"msg_alarm": {}}` → `{"enabled": "off", "alarm_mode": ["siren", "light"], "light_type": "0", "siren_type": "Alarm 1", "siren_duration": 30, "siren_volume": "5"}`; `getSirenStatus` → `{"status": "off", "time_left": 0}`; `getSirenTypeList`, `getLightTypeList` flat lists. A write names the modes as the camera reports them: a C420 behind an H200 on 1.7.7 refused every alarm write that used the mode `sound` (code 66507), where it reports `siren` and `light`. |
| Last alarm | Yes | `getLastAlarmInfo` with `{"system": {"name": ["last_alarm_info"]}}`. |
| SD card state | Yes | It tells nothing of the card of the hub, where these cameras record: a C400 behind an H200 on 1.7.7 answered an empty `harddisk_manage` while its recordings were on the card of the hub. Other children answer the four members of a device without card, `status` `offline`. Unconfirmed: what a child with a card slot of its own answers. |
| Recordings | Yes | The days are searched by month, and a day by Unix times only (not by date); see [cameras/storage-and-recordings.md](cameras/storage-and-recordings.md). The C400, C420 and D230 have no card slot: their recordings are on the card of the hub. Unconfirmed: whether a child with a slot of its own records there. |
| Stills, live view, recordings, speaker | Yes, through the media service of the hub | The hub's media port (8800) with `deviceId` in the request line, or `camera_mac` for the recordings; see [media](#media-of-a-child). |
| Connection (`getConnectionType`), IP address, daylight saving rule, diagnose mode, automatic firmware upgrade, scheduled reboot | No | The child does not answer them; its signal is in its identity. |
| `getAlertConfig`, tamper detection | No | The flat alarm read stands in. |
| Restart, SD card format | Not through the relay | Unconfirmed: whether a paired camera accepts `rebootDevice` relayed. |
| RTSP, ONVIF | No | A paired camera has no address of its own on the LAN to serve them, and an H200 does not serve them for it. Unconfirmed: whether an H500 does (see [Events](#events)). |

### Media of a child

The hub serves the media of its children on its own media port (TCP 8800),
with the protocol of the media service of a camera
([media.md](../protocols/media.md)) and these differences:

- The request line names the child and the kind of stream:
  `POST /stream?deviceId=<child device_id>&playerId=<client id>&type=<kind> HTTP/1.1`,
  where `type` is `sdvod` for stills (with an empty `start_time`) and `video`
  for the live view and the speaker.
- For the recordings and thumbnails on the card of the hub, it is
  `POST /stream?camera_mac=<MAC>&type=download&playerId=<client id>&media_type=<0 or 2> HTTP/1.1`,
  with the MAC address of the child as twelve hexadecimal digits in upper
  case. An H200 on 1.7.7 also accepts a recording asked on a `type=sdvod`
  connection, but never sends anything there.
- The header `X-Client-UUID` carries the same client identifier.
- The login is the digest login of the media service, with the TP-Link
  account of the hub.
- A connection is bound to the kind of stream of its first request.

An H200 on firmware 1.7.5 also serves the recordings on its card with a
fuller request: the camera named by `deviceId`, a digest login with SHA-256
over the whole request target, and a `download` control part naming the
camera by `dev_id`; see
[media.md](../protocols/media.md#recordings-stored-on-a-camera-hub). The
integration asks for a recording or a thumbnail with `type=download` first,
then with `type=sdvod` when the hub sends nothing, and remembers which one
brought something; see [media.md](../protocols/media.md#hub-children).

Unconfirmed: on an H200 with firmware 1.7.7, the media session of a paired
C420 connects but no byte arrives (live view and stills), or stills time
out; captures on that firmware would confirm it.

One H500 on firmware 1.3.20 accepted a live session (`type=video`) for the
cameras it lists apart, a battery TD21 and a wired C575D, then sent no video
within 40 to 90 seconds: the live view of such a camera comes from the camera
itself.

## Refresh constraints of children

- A paired camera sleeps like any battery camera. A relayed request wakes
  it, which costs battery and takes time: a child
  should be read at the pace of a battery camera (every 10 minutes at most),
  while the hub itself is read every 30 seconds, or every 5 seconds when
  sub-GHz devices are paired, whose state only the hub list gives.
- The hub tells at each of its refreshes which children it reaches
  (`online` of the child list). A child the hub reports offline will not
  answer a relay; a client avoids sending it writes.
- Requests to the hub and to its children share one session and one
  connection: they must not interleave, and a slow relay to a sleeping child
  delays the reads of the hub.
- An H200 keeps one session per account: two clients that log in with the
  same account, the Tapo app included, end each other's session, and the one
  displaced gets `-40401` (firmware 1.7.7). One H200 on 1.7.5 also refused
  new logins for at least six minutes after a client was stopped without
  closing its session, without announcing suspended logins, and took one at
  once after a clean close.
- Child lists are paged by 10; a hub with many children costs one request
  per page.
- Media sessions to children go through the hub; stills of a child wake it
  like any request.
- The hub refuses the same request received twice within one second
  (−40109): identical reads must be at least one second apart.
- An H200 on firmware 1.7.5 closes its HTTP connection from its side right
  after each answer, although the answer announces
  `Connection: keep-alive`, so a request sent on a connection kept from an
  earlier exchange fails, even one that follows the answer within a
  millisecond, as the first request after a login does. The integration
  therefore sends every request of the camera dialect, those of a camera
  hub included, on a connection of its own that carries
  `Connection: close` and is closed once the answer is read (see
  [../protocols/transports.md](../protocols/transports.md#http-exchanges)),
  while the devices of the smart dialect keep their connections between
  requests. A read that failed on a broken connection is sent again once,
  on the same session, after a pause of 0.25 seconds (`CONNECTION_PAUSE` in
  `custom_components/tapo_kasa/client/const.py`). A write that failed so is
  not sent again, a failed step of its login included, unless the hub
  refused the connection (`TapoKasaRefusedError`: opened again after 1, 2
  and 4 seconds once a query of the connection succeeded) or turned the
  session down before running the request (`TapoKasaSessionLostError`:
  sent again once on a new session); see
  `TapoKasaProtocol._async_attempts` in
  `custom_components/tapo_kasa/client/protocol.py` and
  [../protocols/transports.md](../protocols/transports.md#what-a-client-does).

## Events

- **No ONVIF.** A paired camera has no address of its own on the LAN, so
  no ONVIF service of its own can be reached, and the integration opens no
  ONVIF session to a hub or its children: no detection of theirs is pushed.
  An H200 has no ONVIF service: a port scan shows TCP 443 and 8800 open and
  the other ports filtered, so that a connection to port 2020 is not refused
  but times out (seen on firmware 1.7.7 too), and a client that waits on it,
  when it stops for example, hangs.
  Unconfirmed: whether an H500 serves the detections of its cameras over
  ONVIF on its own address; a port scan of an H500, or an ONVIF client
  pointed at its port 2020, would tell.
- **Last alarm.** The detections of a paired camera are only known from its
  `getLastAlarmInfo` at each refresh, from `last_activity_timestamp` in
  its identity, and from the detection list of its recordings
  (`searchDetectionList`, see
  [events.md](../protocols/events.md#detection-list-of-the-memory-card)).
  The detection list answers through the hub: a C420 behind an H200 answered
  a relayed search with its detections (`alarm_type` 6, a person).
- **Cameras listed apart.** Through the hub, the detections of the cameras
  and doorbells an H500 lists apart are only known from the detection list
  of their recordings, whose codes are in [H500](#h500) (firmware 1.3.20);
  no faster source of the hub answers on the LAN. The integration reads no
  event of these cameras through the hub.
  A camera attached to an H500 keeps giving its own ONVIF detections at its
  own address (C260, C530WS and C560WS seen). Unconfirmed: that the
  AI-Empowered detection of an H500 delays them; in one home, those of a
  C530WS came after about 2 seconds without it and 6 seconds or more with it.
  An H500 is no client of the ONVIF events of its cameras, as measured with a
  C260 on firmware 1.4.3: it takes none of the detections the camera gives to
  Home Assistant (see
  [events.md](../protocols/events.md#behaviour-and-quirks)).
- **Rings.** When a D230 paired with an H200 is pressed, the hub sends a
  datagram to UDP port 20005 from its own address (see
  [events.md](../protocols/events.md)). A Wi-Fi doorbell sends its own, even
  when a hub rings for it (see [Chime functions](#chime-functions)). The
  datagram of a hub tells that one of its doorbells rang, not which one: with
  a single doorbell the ring is that doorbell's; with several, each
  doorbell's last alarm tells which one rang.
  Unconfirmed: that an H500 announces the rings of a D230 paired with it.
  No doorbell was seen to report a press in its last alarm (see
  [doorbells.md](doorbells.md#last-alarm-read)), so expect such a ring to be
  lost. Unconfirmed: the hub keeps the rings in a ring history (`ringLog`).
- **Siren.** The siren state is polled (`getSirenStatus`); a siren started
  from the Tapo app or by an automation of the hub shows at the next read.

## How the integration models a camera hub

### One entry for the hub and its children

A config entry stands for the hub, reached directly, together with every
device paired with it. The hub is identified like a camera (`async_probe`
in `custom_components/tapo_kasa/client/probe.py`: HTTPS with the AES or TPAP
scheme means the camera dialect) and connected by `async_connect`
(`custom_components/tapo_kasa/client/device.py`), whose negotiation batch
reads the identity and the components of the hub; a hub then reads
`getChildDeviceList`, the cameras it lists apart (`getGeneralDeviceList`,
with `generalCameraManage`) and `getChildDeviceComponentList`. A family
ending in `HUB` is a hub, and each listed child becomes a `TapoKasaDevice`
of its own:

- An entry of category `camera` or `ipcamera` is a camera or a doorbell,
  of the camera dialect. Its `TapoKasaDeviceInfo` comes from the child list
  entry (`alias`, `device_model`, `hw_ver`, `sw_ver`, `mac`), its components
  from its entry of the component list (`name` and `version`); a camera the
  component list leaves out is taken without components.
- An entry of a `subg.` category is a sensor, button, switch, valve or
  accessory of the smart dialect, as on an H100 (see
  [hub-children.md](hub-children.md)); its components come as `id` and
  `ver_code`, and one the component list leaves out while it holds others
  is asked again later.
- Any other entry is left to the hub, logged once, and listed by category
  and model under `skipped` in the diagnostics.
- An entry of the list of cameras listed apart is a camera or a doorbell
  that sends nothing (see
  [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)).
- A camera or doorbell whose own config entry owns its device keeps its list
  entry here, and nothing else: that entry reads and drives it (see
  [One device per product](#one-device-per-product)).
- A child shares the request layer (session and connection) of the hub.
  Every request of a camera child is relayed (`controlChild`) with its
  `device_id`; a sub-GHz child gets one `controlChild` element per method,
  all in one batch of the hub, the answers paired by position.

The diagnostics of the hub give the state of both lists (`child_list` and
`general_list`, the latter `None` for a hub without `generalCameraManage`,
not complete while its read fails, whose hold is then under `backoff` as
`general_cameras`, and not complete either once the hub refused it for
good, which `refused` true tells, with no `general_cameras` hold), the
entries the integration does not take (`skipped`, see
[Malformed entries](#malformed-entries)), and each device the hub lists by
model and kind (`paired`), without any identifier, with whether it is
listed apart (`general`), whether its own entry owns its device (`held`),
whether it is left to another hub (`elsewhere`), whether it waits for an
earlier listing to go (`waiting`), whether the latest read of its list
holds it (`shown`) and whether the search of the network found it
(`found_on_network`); `camera_search` tells how that search goes
(`custom_components/tapo_kasa/diagnostics.py`, described in
[Diagnostics](../integration/architecture.md#diagnostics)).

The children change while the entry runs, without a reload: the child list
is read at each refresh of the hub (all pages); every listed child gets its
entry and reachability; new children are added from a complete list only,
with their components read first; a child missing from a complete list is
out of reach at once and is let go after 3 complete lists without it
(`CHILD_REMOVAL_LISTS`), or at the first one after it was unpaired from
Home Assistant (see [Device registry](#device-registry)). A list that fails or ends short (an empty or short page
before `sum`, another `sum`, a `start_index` mismatch, a page without its
list member, a repeated `device_id`, the 50-page cap, more than 256
entries) is incomplete: it adds and removes nothing, and neither does a
refresh whose component list came without any list while a listed child
waits for its components (see
[Answers without a list](#answers-without-a-list)). `child_num` plays no
part (see [Child list and count](#child-list-and-count)). An entry whose
`device_id` is not 1 to 64 hexadecimal digits is left out of the list and
logged once at warning level, and an entry with a member of the wrong type
is skipped for that list, the device going out of reach after 3 such
lists in a row when its state comes from its entry alone (see
[Malformed entries](#malformed-entries)). The cameras a hub lists apart
follow the same rules within their own list, but for a hub that refuses
that list for good (see
[Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)).

The entry is reloaded, once, when a refresh of the hub reports another
firmware than the one its setup read, outside the setup and the unload, and
logged at info level ("Reloading <entry title> because its firmware changed
from <old> to <new>", `_async_follow_firmware` in
`custom_components/tapo_kasa/coordinator.py`): the components of the hub,
which decide its reads and entities, are read only when it connects. A
child needs no reload: the hub reads the components of a child again once
it lists it with another firmware.

### Reads of the hub and of its children

The reads come from the catalogue and are filtered per device by kind,
component and attachment:

| Device | Reads |
|---|---|
| Hub | Identity, components, connection, IP address, time zone, clock, daylight saving rule, diagnose mode, firmware state, firmware offer, automatic upgrade, scheduled reboot, LED, SD card, siren status, siren configuration, siren sounds, child list, cameras listed apart (with `generalCameraManage`), child components |
| Paired camera or doorbell | Identity, lenses, time zone, clock, firmware state and offer, LED, SD card, privacy mode, privacy zones, notifications, detections, image reads (each through the method that owns its field), alarm reads (the flat `getAlarmConfig` first), last alarm, audio, video, record plan, and the motor and extra reads its components allow |
| Paired sub-GHz device | Its entry of the hub list, and the slow smart reads of its type (see [hub-children.md](hub-children.md#what-the-integration-does-today)) |
| Camera or doorbell listed apart | None: its entry of the list of cameras listed apart, which the hub reads with `getGeneralDeviceList` after its child list |

The reads the catalogue sends only to a device reached directly
(connection, IP address, daylight saving rule, diagnose mode, automatic
upgrade, scheduled reboot, the older alarm read, the child lists) are never
relayed.

How the reads share the connection of the hub:

- The cameras and doorbells paired with the hub are read on their own
  schedule (see [Coordinators](#coordinators)), one after the other,
  through the connection of the hub, after its regular reads. Each of their
  reads is given the time limit of any read, 10 seconds
  (`DEFAULT_TIMEOUT` in `custom_components/tapo_kasa/client/const.py`),
  rather than the shorter limit of slow reads, since the hub may have to
  wake a battery camera before it answers and every entity of the camera
  hangs on that answer.
- Once a camera answered its identity read on the connection, its
  scheduled reads are slow reads of the hub: they take their turn with the
  slow reads of the other devices of the hub, the device served longest
  ago first, and a refresh whose turn does not come within 4 seconds
  (`SLOW_READ_TIMEOUT`) sends nothing and leaves its reads due for the next
  refresh, so that the regular reads of the hub stay on time while the hub
  relays another read or makes one of its own hourly or daily reads. A
  read that must come at once, after a change made from Home Assistant or
  a ring the hub announces, and the reads of a camera that has not answered
  its identity yet, wait for their turn as long as it takes instead
  (`TapoKasaDevice.async_refresh` in
  `custom_components/tapo_kasa/client/device.py`, `TapoKasaGate` in
  `custom_components/tapo_kasa/client/protocol.py`).
- The sensors, buttons, switches and valves take their state from each
  read of the hub. The hub also relays the few reads they answer
  themselves, each only while an enabled entity needs it once it answered:
  the usage of a switch, the boost and hold of a KE110 and the next
  schedule of a valve every 10 minutes, the cloud connection, the double
  press setting and the firmware download every hour, the firmware offer
  and the temperature source of a valve every day (see
  [hubs.md](hubs.md#refresh-strategy)).
- The daily firmware checks of the hub and of its cameras take turns, and
  each lets the cycle of the trigger logs and the state poll of the hub go
  first (see [hubs.md](hubs.md#firmware-of-the-hub-and-of-its-children)).

### Coordinators

The hub has a `TapoKasaHubCoordinator`
(`custom_components/tapo_kasa/hub.py`), which also brings the devices it
lists in line after each refresh, and each child a `TapoKasaCoordinator`
(`custom_components/tapo_kasa/coordinator.py`):

- The hub is read every 30 seconds (`UPDATE_INTERVAL`), or every 5 seconds
  (`HUB_UPDATE_INTERVAL`) while sub-GHz devices are paired with it; a
  battery powered child, a sub-GHz child and a camera listed apart every
  600 seconds (`BATTERY_UPDATE_INTERVAL`), the state of a sub-GHz child and
  of a camera listed apart coming with each read of the hub.
- A camera or doorbell whose own entry owns its device has a coordinator
  that sends nothing and has no interval (`held`): it only passes on what
  the lists of the hub tell of the camera.
- At setup, the hub is read first and must answer; the children are then
  read one after the other (they share the connection), and a child that
  does not answer does not hold the setup back (its `ConfigEntryNotReady` is
  suppressed in `async_setup_entry` of `custom_components/tapo_kasa/__init__.py`).
  Until it answers, its coordinator publishes the identity learned from the
  child list, so the device exists and gets its entities later. A login the
  hub refuses while a child is read, for its scheme
  (`TapoKasaUnsupportedError`) or as one of a local application
  (`TapoKasaCompatibilityError`), is the hub's: it fails the setup, which
  Home Assistant tries again with its backoff.
- The coordinator of a child follows the one of the hub: as soon as the hub
  reports the child out of reach or back, or stops or starts answering, the
  child's entities change availability, without waiting for the child's
  own refresh.
- The trigger logs of the sub-GHz children with an enabled event entity are
  read by the poller of the hub every 1 to 5 seconds (see
  [hubs.md](hubs.md#reading-the-log-without-losing-or-repeating-events)).

### Device registry

Each product is one registry device, found by the same identifiers whichever
config entry reaches it (`custom_components/tapo_kasa/identity.py` for the
identifiers, `custom_components/tapo_kasa/placement.py` for the device they
find, `custom_components/tapo_kasa/products.py` for its owner, described in
full in [Device registry](../integration/architecture.md#device-registry)).
Two identifiers name a device of a hub:

- its **MAC address**, in lower case with colons, for a camera or a doorbell
  whose address in the list of the hub tells it apart: it is an address, not
  all zeros nor all ones, not that of the hub, and no other device of the
  hub is known by it already. Of two devices listed with one address, the
  first one keeps it, the child list being taken before the cameras listed
  apart;
- its **link identifier**, the MAC address of the hub, `_`, then the
  `device_id` the hub lists the device under.

| Registry field | Hub | Paired camera or doorbell | Camera or doorbell listed apart | Paired sub-GHz device |
|---|---|---|---|---|
| Identifiers | `(tapo_kasa, <MAC address>)` | `(tapo_kasa, <MAC address>)` and `(tapo_kasa, <hub MAC address>_<device_id>)` | the same two | `(tapo_kasa, <hub MAC address>_<device_id>)` alone |
| Connections | MAC address of the hub | MAC address of its entry of the list | MAC address of its entry | none |
| Unique ids of its entities start with | the MAC address | the MAC address | the MAC address | the link identifier |
| Manufacturer | `TP-Link` | `TP-Link` | `TP-Link` | `TP-Link` |
| Model | `H200` or `H500` | `device_model` of the child | `device_model` of its entry | `model` of the child |
| Name | `device_alias` of the hub | `alias` of the child entry, then `device_alias` of its identity | `alias` of its entry | decoded `nickname`, else the model |
| Hardware and software versions | of the hub | of the child | none from the hub; those its own entry reads, if any | of the child |
| Via device | none | the hub | the hub | the hub |

A camera or doorbell whose listed address tells it apart from nothing is
known by its link identifier alone, without connection, and its entities are
named after that identifier. No hub is known to list a camera with the MAC
address of the hub. The identifier chosen for a camera is recorded
(`TapoKasaRecord` in `custom_components/tapo_kasa/record.py`) and never
changes afterwards, whatever the hub lists later.

A device may carry more identifiers than these two:

- the link identifier of each hub that has linked the camera (a second hub
  that lists it adds its own only once it takes the camera over);
- the unique id of its own entry, when that is another address than the one
  the hub lists;
- the address the hub lists it with, when the hub starts to list another one
  for a camera already known by an address: the camera keeps the identifier
  it was recorded with, and is found by the address once it is paired again.
  The address of the hub, one that another device or another entry, ignored
  ones included, is known by, and one that two devices of the hub share are
  left out, and a camera known by its link identifier alone gets none.

**The link to the hub** (`via_device_id`, shown as "Connected via") says that
the hub lists the device at the moment. The hub writes it at each refresh,
also on a device another entry owns, and removes it when it no longer lists
the device.

**A device the hub no longer lists**, after 3 complete lists without it
(`CHILD_REMOVAL_LISTS`), is let go:

| Device | What happens |
|---|---|
| Camera or doorbell | It stays in Home Assistant, without its link to the hub and without the entities the hub gave it, with its name, area and labels: it may still be on the network, and can be set up on its own, paired with a hub again or deleted. If it has an entry of its own, only the link and the three entities of the hub's list go. |
| Sub-GHz device | It leaves Home Assistant. It comes back with its settings when the same hub lists it again under the same `device_id`. |

The hub tells a sub-GHz device from a camera by its kind while the client
keeps the device, and by its Unpair device button otherwise, which every
sub-GHz device gets and which the entity registry keeps, enabled or not. A
sub-GHz device whose button was deleted from that registry stays like a
camera, without entities, and can be deleted.

The same is done, once per setup of the entry, for the devices linked to the
hub that it stopped listing while Home Assistant was stopped, and for those
no longer linked to it that still have entities its entry provided, such as
a camera another hub took meanwhile: once the child
list was read in full 3 times, each time with the list of cameras listed
apart, when the hub reads one, either read in full too, failed and held
back, or refused for good (Unconfirmed: whether a hub that refuses the read
answers it later). The cameras recorded as listed apart are spared by that
step, and let go after 3 complete lists of these cameras alone, whatever
the child list (see
[Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)): a hub
that fails or refuses every read of these cameras never lets them go, and
the user can delete them.

**Deleting a device by hand** (`async_remove_config_entry_device` in
`custom_components/tapo_kasa/__init__.py`) is refused while the device
stands for something, with a translated error that names the device and the
hub as Home Assistant shows them. The first row that applies decides:

| Device | Refusal |
|---|---|
| The hub, or a camera or doorbell that belongs to its own entry | "{device} stands for its config entry and cannot be deleted on its own: delete the config entry instead" (`remove_root_device`); while a hub lists it, "{device} is listed by {hub}: detach it from the hub in the Tapo app, then delete its config entry" (`remove_listed_root_device`) |
| Sub-GHz device the hub lists | "{device} is still paired with {hub}: unpair it with its Unpair device button or in the Tapo app, after which it leaves Home Assistant by itself or can be deleted" (`remove_paired_device`) |
| Camera or doorbell of the child list | "{device} is still paired with {hub}: unpair it from the hub in the Tapo app, after which its device stays in Home Assistant, to be deleted or set up on its own" (`remove_paired_camera`) |
| Camera or doorbell listed apart | "{hub} still lists {device}: remove it from the hub in the Tapo app, after which its device stays in Home Assistant, to be deleted or set up on its own" (`remove_listed_camera`) |
| Camera or doorbell this hub no longer lists, whose own entry is disabled, cannot reach it or has never connected, so that its device still belongs to the hub | `remove_root_device`, as for a device its own entry owns |
| Camera or doorbell another hub lists, which takes it over | `remove_listed_camera`, with the name of that hub |

- The hub lists a device when the latest read of its list, the child list or
  the list of cameras listed apart, got the list in full and that list holds
  it. While the entry of the hub is not loaded, a device counts as listed as
  long as it is linked to the hub, and what the hub left in Home Assistant
  chooses the message: the record tells the cameras listed apart, the Unpair
  device button the sub-GHz devices, and any other device is a camera or
  doorbell of the child list.
- Any other device can be deleted at once: one the latest complete list
  misses, even while the client waits for more lists before it lets it go,
  and one whose latest list read was not in full, as from a camera hub that
  answers without any list once its last device is unpaired, or whose
  latest read of the cameras it lists apart failed or was refused for good.
  It comes back only once a list read in full after the deletion holds it
  again.
- The repair issues of every device deleted are deleted with it.

### One device per product

A product is one device in Home Assistant, however it is reached. A camera
or doorbell a hub lists, in its child list or apart from it, may also have
a config entry of its own, reached directly: an H500 lists its cameras,
which keep their own address on the LAN, and a camera listed apart by an
H200 is reached directly too. Both entries then act on **one device**, with
one name, one area and one page, on which each adds what only it can tell.
The device keeps its registry id for life, so the automations, the
dashboards and the history survive every change below.

#### Which entry owns the device

Home Assistant gives a device one owner. The own entry of a camera takes the
device once it has connected to the camera, and keeps it from then on while it
is enabled, whatever its state; before that, and while it is disabled, the hub
that lists the camera owns the device. A camera or doorbell of the child list
is the one exception: it goes to the hub, which relays for it, while its own
entry cannot reach it. At each refresh, and as soon as an entry is added,
enabled, disabled, connects, fails or is removed, the hub weighs who owns the
device of each camera and doorbell it lists (`async_product_entries` in
`custom_components/tapo_kasa/products.py`):

| Entry of its own | Camera listed apart | Camera or doorbell of the child list |
|---|---|---|
| None, or disabled, or ignored | The hub: its three settings | The hub: everything the camera answers through it |
| Never connected | The hub: its three settings | The hub, within reach or not |
| Connected | Its own entry: stream, events, settings, recordings; the hub adds its three settings | Its own entry: stream, events, settings, recordings; the hub sends nothing to the camera |
| Unable to connect (setup retry or error), after it took the device | Its own entry, unavailable, with the three settings of the hub | The hub, once it reports the camera within reach, and from then on, within reach or not, until the own entry connects: see [Relayed takeover](#relayed-takeover) |
| Starting | Whichever of the two owned it before | Whichever of the two owned it before |

An entry stands for a camera when the registry device of the camera carries
its unique id, when the identifier the device reported at its login, which the
entry keeps (`device_id`), is the one the hub lists, or when its unique id is
the MAC address of the camera; when several entries do, the first one that is
not disabled, in this order, may own the device. The `device_id` of the child
list is the one the camera reports itself. Unconfirmed: the same for a camera
listed apart, whose `device_id` has the form of a camera's own; the MAC
address alone tells otherwise.

What this gives in practice:

- **Adding a camera the hub already shows**: its device moves to the new
  entry as soon as that entry has connected to the camera, and gains the
  direct entities next to those of the hub. Entities
  both would give, such as privacy mode, keep their entity id, name and
  history.
- **Disabling its own entry**: the hub takes the device back at once, with
  what it can give; enabling the entry again gives it back.
- **Deleting its own entry**: the device stays, with the hub, as long as
  the hub lists it. A camera listed apart keeps its three settings only.
- **Deleting the hub**: a camera with an entry of its own only loses its
  link and the entities of the hub, and one the hub owned in place of that
  entry goes to it ("Handing %s back to its own entry, %s", info), even when
  it is disabled or cannot reach the camera. A camera without one goes at
  once to another connected hub of the integration that lists it, or that had
  left it to the hub deleted, unless the latest list that hub read in full
  misses it: the device keeps its id, area, name and labels, and the
  entities both hubs provide keep their entity ids and the helpers that
  follow them ("Handing %s back to %s, which lists it", info;
  `_async_successor` in `custom_components/tapo_kasa/__init__.py`). The other
  entities of the hub deleted leave: all of them when one hub relays for the
  camera and the other only lists it apart, since the two lists feed no
  entity in common. The camera then has its three settings only, or
  everything the other hub relays. When that hub is not connected,
  the camera leaves with the hub deleted and comes back at the first refresh
  of the other one, with its settings but without those helpers. When no
  other hub lists it, it leaves too, and comes back with its settings when
  the same hub is added again within 30 days, or when it is set up on its
  own.
- **Disabling the hub**: a camera whose own entry owns its device keeps it,
  and the entities of the hub on it are disabled until the entry of the hub
  is enabled again. A camera the hub owns, because it has no entry of its own
  or because that entry cannot reach it, is disabled with the hub, until its
  own entry connects, the hub is enabled again or another hub that lists the
  camera takes it over.
- **Actions** aimed at the device reach the camera once, through the entry
  that owns it.

#### Relayed takeover

A battery camera or a doorbell paired with an H200 uses the radio link of
the hub, and leaves the home network. If it also has an entry of its own,
that entry can no longer reach it, while the hub relays for it. The device
then goes to the hub, so that it stays usable:

1. the entry stops reaching the camera, and is set up again once, since a
   hub relays for it;
2. its setup fails with "{hub} relays this device through its own radio
   link, so it cannot be reached on the network: it is shown through {hub}
   until it joins the network again" (`relayed_by_hub`), without any repair
   issue of an unreachable device;
3. the hub takes the device at its next look, provided it reports the
   camera within reach, and gives everything the camera answers through it,
   its rings included; it then keeps the device, within reach or not;
4. Home Assistant keeps trying the entry. As soon as it connects, as once
   the camera is back on Wi-Fi, the device returns to it.

The same happens when the entry fails for another reason, such as refused
credentials, while the camera is paired with the hub. A camera listed apart
is never taken over this way, since the hub relays nothing to it: once its own
entry has connected to it, its device stays with that entry.

#### Two hubs, and a camera paired again

- **Two hubs list one camera** (the hub it was attached to before may keep
  listing it, or two hubs may each list it): it is one device, linked to one
  hub. The hub that links it keeps it as long as its lists show it, within
  reach or not, and the other one adds nothing ("Leaving %s to another hub,
  which already shows it", info). A hub that merely stops answering keeps it
  until its entry is reloaded or Home Assistant restarts. The second one
  takes it over once the first no longer lists it, or when the entry of the
  first is disabled or fails ("Showing %s, which no other hub shows any
  more", info), with the same device and the entities both hubs provide; it
  gets it at once when the entry of the first is deleted, as told under
  Deleting the hub above.
- **A camera paired again** with the same hub may be listed under a new
  `device_id` (Unconfirmed: whether a hub keeps the identifier of a camera
  paired again; the one it lists is the camera's own, but TP-Link asks for a
  camera to be removed or reset before it joins another hub, and a reset may
  change it). While the hub may still list the earlier one, the new
  listing waits, without entities ("Showing %s again once %s drops its
  earlier listing", info); the camera then finds its device again by its MAC
  address. A camera known by no address of its own gets a new device.
- **Two listings with one MAC address**, both in lists read in full, are two
  devices: the first one, the child list being taken first, is known by the
  address, and the other one by its link identifier, unless one device
  already carries both. An address belongs to the listing the hub shows or
  recorded under it, or whose registry device carries it, before any other.
  No list seen held two such entries.
- **A hub replaced** by another one: the new hub takes the cameras over the
  same way; the sub-GHz devices, which are known by their hub, are new
  devices.

#### Limits

- At most 64 devices new to Home Assistant are added per hub and per day
  (`CHILD_ADOPTIONS`); the others wait, with one warning. A device that has a
  registry device already does not count.
- A camera Home Assistant holds twice, as when it was paired again and got a
  new device before anything told that the two are one, is merged only by the
  user: a warning names it ("%s has %s devices in Home Assistant, %s keeps
  the one it owns: the others can be deleted").
- Once the own entry of a camera and its registry device are both deleted,
  nothing joins the address the hub lists it with to the one the camera
  reports, should the two differ: the camera starts afresh.
- A removal of an entry that Home Assistant did not store in full, as when
  the power is cut within seconds of it, is ended at the next start, before
  an entry is set up (`async_end_removals` in
  `custom_components/tapo_kasa/__init__.py`): each camera goes to the entry
  or the hub that stands for it. Home Assistant runs the integration only
  when at least one of its entries is enabled: with every entry left
  disabled, it deletes the devices of the entry removed for good by itself.

### Cameras found on the network

A hub tells the MAC address of the cameras and doorbells it lists apart but
not where they are, and gives only three settings of them. The entry of a
hub therefore looks for them on the home network and offers to set each one
up on its own (`custom_components/tapo_kasa/discovery.py`, described in full
in [Camera search](../integration/architecture.md#camera-search); the
datagrams in
[Search of a network](../protocols/discovery.md#search-of-a-network)).

1. The hub entry is set up, or the hub lists a new camera: a discovery
   datagram goes to the broadcast addresses of the networks Home Assistant is
   on, then every 15 minutes as long as a listed camera has no entry, or one
   that cannot reach it at its IP address, and was not offered. When the hub
   is on another private network, which no broadcast reaches, the other
   addresses of its /24 network are asked one by one as well, at most every
   15 minutes after a new camera and every 6 hours otherwise.
2. A camera that answers with a MAC address the hub lists apart, as a camera
   or a doorbell of the same model, appears among the discovered devices
   under the name it has in Home Assistant. Cameras, doorbells, chimes and
   hubs no hub lists that answer are offered too, under their model.
3. The confirmation names the hub (step `discovery_confirm_hub` of
   `custom_components/tapo_kasa/config_flow.py`): set up on its own, the
   camera stays one device, linked to the hub, which keeps adding what only
   it lists.
4. The password of the TP-Link account is asked for, which needs Third-Party
   Compatibility on in the Tapo app, then, for a camera on mains power, the
   camera account its streams and detections need. The device of the camera
   moves to the new entry with its settings.

Rules of the offer:

- each camera is offered once per setup of the hub entry; one the user
  ignores is not offered again until the ignored entry is deleted, and one
  whose offer was closed comes back at the next start or reload of the hub;
- the search stops once each camera has an offer, or an entry that is not
  waiting for its device at an IP address;
- DHCP discovery offers the same cameras when they join the network: the two
  meet in one offer, and the text names the hub alike;
- an offer keeps the address its device was found at for as long as it waits:
  neither DHCP discovery nor a search replaces it when the device takes
  another address, and its login then fails with `cannot_connect` when
  nothing answers there. When another device that accepts the account took
  the address, the offer ends with `already_configured` if that device has an
  entry; otherwise an offer of the search ends with `unsupported_device`,
  while one of DHCP discovery goes on with that other device. The device is
  added by its current address, which closes the offer;
- an entry of a camera that waits for its device at an IP address the camera
  has left is given the address the camera answers from;
- a camera that never answers, on a network that blocks the datagrams for
  example, is added by hand with its IP address.

A discovered device, by DHCP or by the search of a hub, that no hub lists by
its MAC address is looked for again by the identifier it reports once the
account is accepted: a hub that lists that identifier is named right then
(step `hub_confirm`), before the camera account is asked for.

A battery camera or doorbell asleep answers the datagram on UDP 20004 without
waking (C425, C460 and TD21, none of them attached to a hub). One datagram may
stay without answer, and a first answer may take 1 to 2 seconds. A camera on a
guest network, or on the private Wi-Fi of the hub, is not expected to answer.
Unconfirmed: that the cameras and doorbells a hub lists apart answer the same
way while they are attached to it. A capture of their answers would confirm it.

### Availability

| Device | Available when |
|---|---|
| Hub | Its last refresh succeeded. |
| Paired camera or doorbell | Its last refresh succeeded, the hub's last refresh succeeded, and the hub lists it `online`. After a new connection to a hub whose child list has not been read in full since, a camera registered before has no coordinator and its entities are unavailable until a list read in full holds it. Once its own entry owns its device, the state of that entry decides instead (see [One device per product](#one-device-per-product)). |
| Paired sub-GHz device | The hub's last refresh succeeded and its entry is not `offline` (see [hub-children.md](hub-children.md#availability)); it goes out of reach too once the hub listed it with a malformed entry 3 times in a row (see [Malformed entries](#malformed-entries)). |
| Camera or doorbell listed apart | The hub's last refresh succeeded and the hub lists it: it goes out of reach once a complete list of these cameras misses it, once the hub listed it with a malformed entry 3 times in a row (see [Malformed entries](#malformed-entries)), or once the hub refused the list for good; a list not read in full, and a read of the list that fails and is held back, leave it as it was. After a new connection to a hub that has not answered the list in full so far, having refused it for good, failed every read of it or answered it short of a list read in full, it has no coordinator and its entities are unavailable until the hub answers a list read in full that holds it. The entities its own entry provides, if any, do not depend on the hub (see [One device per product](#one-device-per-product)). |
| An entity of any | The above, and its value is present in the latest snapshot. The ring event of a doorbell alone on its hub also stays available while the refreshes fail, as long as the announcements of the hub are received and the hub does not list the doorbell out of reach (see [doorbells.md](doorbells.md#event-entity)). |

A write to a child the hub reports out of reach is refused without any
traffic (`TapoKasaChildOfflineError`, translated `child_offline`).

### Entities

| Device | Entities |
|---|---|
| Hub | Siren (`siren`); siren sound (`select`); siren volume (`number`, slider 1 to 10) and duration (`number`, 1 to 6000 seconds); LED and diagnose mode (`switch`, diagnose mode disabled by default); automatic reboot and automatic update (`switch`); scheduled reboot time and time zone (`select`, both disabled by default); restart, pair and SD card format (`button`, format disabled by default and available only with a card); link type, Wi-Fi signal and network name when on Wi-Fi, IP address and device time (both disabled by default), SD card state (and space and usage on an H500), last automatic reboot (`sensor`); firmware (`update`) |
| Paired camera | Still camera (`camera`, no stream); battery, signal strength, last alert, SD card sensors when answered (`sensor`); privacy mode, LED, notifications, detections, flip, lens distortion correction, recording and audio switches (`switch`); sensitivities, night vision, light frequency, spotlight and alarm settings (`select`, `number`); spotlight (`light`); alarm (`siren`); speaker (`media_player`); firmware (`update`); each when its read answers |
| Paired doorbell | The entities of a paired camera, plus the doorbell ring (`event`) |
| Paired sub-GHz device | The entities of [hub-children.md](hub-children.md), with their unpair button |
| Camera or doorbell listed apart | Recording to hub storage, Continuous recording and Backup Wi-Fi (`binary_sensor`, diagnostic, disabled by default; see [Cameras listed apart](#cameras-listed-apart-getgeneraldevicelist)) |
| Camera or doorbell with an entry of its own that owns its device | From the hub, only the three sensors of the row above for one listed apart, and nothing for one of the child list; everything else from its own entry, on the same device (see [One device per product](#one-device-per-product)) |

The siren of the hub, as built: a turn on with a tone, volume or duration
first writes them in one `setSirenConfig` `{"siren": {...}}` (the volume
as `ceil(level × 10)` within 1 to 10, written as text unless the hub reports
it as a number), then sounds the siren with `setSirenStatus` `{"siren":
{"status": "on"}}`; a turn off sends `"off"`. A volume level of 0 raises the
error `siren_volume_zero`, a tone the hub refuses as an invalid parameter
`unknown_tone`, and a duration outside 1 to 6000 seconds
`siren_duration_range`. The tones offered are the names of
`siren_type_list` in the order of the hub; since the hub sends that list,
at most the first 64 names are offered, and any name longer than 255 characters (the longest state Home Assistant keeps) is left out; a list cut either way is logged once at debug level (`_offered` in `custom_components/tapo_kasa/entity.py`). Home Assistant itself
refuses a tone that is not among those offered.
The hub takes several settings in one `setSirenConfig`. Unconfirmed: what
volume 0 does on a hub.

The **Pair** button (component `childQuickSetup`) runs the pairing of
[hubs.md](hubs.md#pairing-and-unpairing) in the background, with the
categories `getSupportChildDeviceCategory` answers, `ipcamera` sent as
`camera`, or `subg.trv`, `subg.trigger`, `subg.plugswitch`, `camera` and
`ipcamera` when it answers nothing. The new children appear without a
reload.

Not created for a hub or its children: RTSP streams, ONVIF detection
sensors and the clock button (they need RTSP or ONVIF, which the integration
does not open to these devices, see [Events](#events));
restart and SD card format for a camera child (they are offered on the hub
only). A camera with an entry of its own has all of these on its device.

The recordings of the children are offered in the media browser, the hub
listing its cameras, each with its days, a year of them at a time
(`custom_components/tapo_kasa/media_source.py`);
the cameras listed apart are not among them, and a camera whose own entry
owns its device is browsed under that entry only.
Stills and the speaker of a child go through the media service of the hub
with the child's `device_id`, and its recordings and thumbnails with its MAC
address first (`TapoKasaMediaSession` in
`custom_components/tapo_kasa/client/media.py`).

### Rings

The entry registers the hub with the ring listener while it holds a doorbell
paired with it (`custom_components/tapo_kasa/rings.py`): the registration is
made when the first such doorbell comes, and withdrawn when the last one
leaves or the entry unloads. A doorbell listed apart does not count, since the
hub relays nothing to it, and neither does a doorbell whose own entry owns its
device: that entry fires its rings, once, and the hub fires them while it owns
the device (see [Relayed takeover](#relayed-takeover)). A ring announcement
from the hub goes at once to the doorbell the hub owns only when the hub pairs
no other doorbell, not even one another entry owns; otherwise the doorbells
the hub owns are read at once, after the hub itself when its failed refreshes
left them unavailable, and the ring is fired on the one whose last alarm
reports it, so the ring of a doorbell another entry owns fires none of them,
and that entry learns it from the last alarm of its doorbell at its next
refresh. A doorbell that does not record its rings in its last alarm loses the
rings it announces through a hub it shares with another doorbell
(`custom_components/tapo_kasa/event.py`).

### Status

| Device type or feature | Status |
|---|---|
| H200 | Supported |
| H500 | Supported: identified and driven like the H200; its child lists add and remove no device while answered without any list, its sub-GHz devices come from its child list as on an H200, and its cameras and doorbells from its list of cameras listed apart (see [H500](#h500)) |
| Cameras and doorbells paired with a camera hub | Supported |
| Sensors, buttons, switches and valves paired with an H200 or H500 | Supported (see [hub-children.md](hub-children.md)) |
| Hub identity, connection, firmware, LED, diagnose mode, time zone, scheduled reboot, restart | Implemented |
| Siren of the hub (state, sound, volume, duration) | Implemented: sound, volume and duration given at start are written before the siren sounds; a volume of 0 is refused (`custom_components/tapo_kasa/siren.py`, `custom_components/tapo_kasa/number.py`) |
| SD card of the hub (state, format) | Implemented |
| Circular recording of the hub | Not implemented |
| Matter setup information | Not implemented |
| Ring history (`ringLog`) | Not implemented |
| Pairing of children | Implemented: Pair button of the hub |
| Unpairing of children | Implemented for sub-GHz children (their Unpair button); Not implemented for cameras and doorbells, which are unpaired in the Tapo app |
| Cameras and doorbells listed apart (`getGeneralDeviceList`) | Partially implemented: a device each, with three settings as binary sensors, disabled by default, kept as they are while the hub fails the read on a connection on which it answered the list in full before, and left with their registry device and their entities unavailable on a connection on which the hub has not answered the list in full yet, as after a restart whose reads of the list all failed so far, the read being asked again after each hold, and unavailable while the hub refuses the read as a request it does not know before it answered it, which is asked again only at the next connection or once a read of the identity of the hub reports another firmware; their devices stay, linked to the hub until 3 lists read in full miss them; no still, stream, event or control through the hub, and the recordings the hub keeps for them are not offered (Not implemented) |
| One device per product | Implemented: one registry device for life, owned by the own entry of the camera or by the hub, with the entities of both; Unconfirmed: that a hub lists a camera listed apart under the identifier the camera reports itself |
| Relayed takeover of a camera its own entry cannot reach | Implemented for the child list |
| Two hubs listing one camera | Implemented: the hub that links the camera keeps it, the other takes over once that one no longer shows it |
| Search of the network for the cameras listed apart | Implemented, over IPv4 (see [Cameras found on the network](#cameras-found-on-the-network)) |
| Discovery of a device a hub lists | Implemented: the confirmation names the hub, before the account is asked for when the hub lists the MAC address of the device, and once the account is accepted when only the identifier the device reports tells it |
| Reload on a new firmware of the hub | Implemented: once, outside setup and unload |
| Refusal to delete a device the hub still lists | Implemented: explicit messages for the hub, sub-GHz devices, paired cameras, cameras listed apart and cameras with an entry of their own |
| Newer media request shape of hub firmware 1.7.5 (`type=download`, SHA-256 digest) | Not implemented |
| Child list, paging, children added or let go | Implemented: live, without a reload; incomplete lists and answers without a list change nothing, a present and empty list is complete, and a child is let go after 3 complete lists without it; `child_num` is not used |
| Relay refusal carried as `err_code` | Implemented |
| Batch fallbacks | Partially implemented: a batch relayed to a camera child that the hub refuses with ±40210 makes the methods of that child travel one per request for a while; a batch of the hub's own methods that fails to run (`1200`) has its methods sent one per request for that query only, and any other refusal of such a batch as a whole (`-1003` included) fails the query: the camera dialect never gives up the batches of the hub itself for a while |
| Availability of children following the hub | Implemented |
| Settings, detections, alarm, spotlight, speaker and firmware of children | Implemented, when the child answers the read |
| Stills of children | Implemented |
| Live view of children | Not implemented: the media session supports it (`async_live`), but no entity uses it |
| Recordings of children | Implemented |
| Battery level of children | Implemented |
| Battery details of camera children (temperature, voltage, charging, low battery, power saving) and their sub-GHz signal | Not implemented |
| Ring announcements of the hub | Implemented, for the doorbells whose device the hub owns |
| Detections of children | Partially implemented: only the last alert sensor, refreshed at the child's pace; no binary sensor |

## Unconfirmed points

- Whether an H500 can hold cameras in its child list at all, whether it
  then names them `camera` or `ipcamera`, and its child reads on firmware
  1.3.8, which were not answered in the one capture of it.
- Whether an H500 ever sends a present and empty list member, which no
  recorded exchange shows.
- Which devices `child_num` counts, which leaves the sub-GHz devices out:
  cameras and doorbells only, as the hubs suggest, and whether the cameras
  listed by `getGeneralDeviceList` are among them.
- Whether an H500 lists its sub-GHz buttons and switches in
  `getChildDeviceList` as it lists its sensors, and whether it accepts a
  radiator valve, while its categories have no `subg.trv`.
- `getGeneralDeviceList` on an H500: answered on 1.3.20, refused as not
  supported (`-40106`) by one hub on 1.3.18, to a request whose parameters
  are not known; the 16 members of its entries, the types of
  `ai_hub_support`, `ai_enhance` and `AI_enhance_enabled`, the meaning of
  the members, and the section names it accepts, all seen on 1.3.20 only.
- Whether `controlChild` reaches a camera an H500 lists apart (refused with
  `-50021` on 1.3.20, possibly working on 1.3.18).
- Why one C410 on 1.2.1 attached to an H200 refuses the password of the
  account at its own login.
- Whether a camera that joined the access point of its hub (Wi-Fi Backup)
  keeps its address on the LAN.
- Whether an H500 refuses the e-mail address of the account on every
  firmware, as it does on 1.3.18, and whether Third-Party Compatibility
  must be on.
- The meaning of `subg_phyid`, and the other roles of
  `matter_controller_occupation`.
- The detection codes of the cameras an H500 lists apart, 6, 10 and 22
  above all, seen on firmware 1.3.20 only.
- Whether a hub keeps the `device_id` of a camera, a doorbell or a sub-GHz
  device paired again, after a reset above all, whether it ever lists one
  product twice, and whether it ever lists a camera with the MAC address of
  the hub, which no list seen does.
- Whether the cameras and doorbells a hub lists apart answer the discovery
  datagram while they are attached to it, as battery cameras on their own do
  even asleep.
- Whether hubs other than an H200 on firmware 1.7.5 close their HTTP
  connection after each answer.
- The meaning of `need_sync_sha1_password`, and of the `childInherit`,
  `localSmart`, `preWakeUp`, `deviceLoad`, `supportRE` and `batCam…`
  components; which children the Matter function bridges.
- Which radio link carries which traffic, and how children are woken.
- The error code of
  `getMatterSetupInfo` on a hub that is not provisioned, and the scan
  categories and answers of the pairing methods (`startScanChildDevice`,
  `getScanChildDeviceList`).
- Whether an H500 keeps the four counters of `getGeneralDeviceList`, and
  whether the read and the hub storage search exist on an H200 below 1.6.
- What a siren volume of 0 does.
- The empty child list of a C400 version 2 kit hub (`child_num` 2).
- The `-40106` refusal of `control_child` by an H200.
- The categories a camera hub scans when pairing, and its answers.
- Whether `getGeneralDeviceList` names a camera by the `dev_id` the camera
  reports in its own identity, as the child list of an H200 does.
- Whether a hub that refuses `getGeneralDeviceList` answers it later, after
  a while, after a restart or after a firmware update, and with which code
  a hub that does not have it refuses it (a method it does not have or
  parameters it does not take).
- Whether a hub ever lists a device with a member of another type than
  those of [Malformed entries](#malformed-entries).
- Whether an H500, and an H200 older than 1.6, send the recordings of a child
  asked by its MAC address.
- Whether a hub serves one media session per camera or one in all: an H500 on
  1.3.20 and one on 1.3.24 refused a session (`503`) beside another one, and
  nothing is known of an H200.
- Whether an H500 announces on UDP port 20005 the rings of a D230 paired with
  it, the read of the ring history, and how the tone the hub plays is chosen
  per doorbell.
- How long a child list comes without its list member during a pairing.
- The maximum number of children per model.
- The code the hub answers for a child out of reach.
- What the hub uses `ext_addr` and `short_addr` for, and the meaning of
  `uptime` and `cam_uptime`, and of `a_type` and `c_opt` in a child identity.
- What the SD card state of a paired camera with a card slot of its own
  describes, and where such a camera records.
- Whether a paired camera accepts a relayed restart or firmware
  installation.
- The media stalls of hub firmware 1.7.7, and which hub firmware still
  serves the older media request shape.
- Whether an H500 serves the detections of its cameras over ONVIF on its own
  address, and whether its AI-Empowered detection delays those the cameras
  give themselves.
