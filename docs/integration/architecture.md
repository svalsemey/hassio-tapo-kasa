# Integration architecture

This document describes how the Tapo / Kasa integration (domain `tapo_kasa`) is built, so that a developer can fix it or extend it without reading the code first. It covers the Python package `custom_components/tapo_kasa` as a whole: the client package `custom_components/tapo_kasa/client`, which talks to the products and imports nothing from Home Assistant, the Home Assistant layer above it, and the test harness under `tests/`. It applies to every model the integration handles: Tapo cameras and doorbells, chimes, camera hubs (H200, H500) with the cameras, doorbells and sub-GHz devices paired with them, and smart hubs (H100, H110, KH100) with their sub-GHz sensors, buttons, switches and radiator valves. The products themselves are described in the [device documents](../devices/README.md) and their protocols in the [protocol documents](../protocols/transports.md).

Everything stated here is read from the code. Symbols are cited by repository-relative module path and name; a module path such as `client/device.py` is relative to `custom_components/tapo_kasa/`.

## Overview

The integration is a local-polling hub integration (`"iot_class": "local_polling"`, `"integration_type": "hub"`). One config entry stands for one device reached directly over the network, the *root device*. When the root device is a hub, the entry also covers the devices paired with it, the *children*, which are reached through the hub's connection: cameras and doorbells paired with a camera hub, and the sub-GHz devices (sensors, buttons, switches, radiator valves) paired with a smart hub or a camera hub. A camera a hub lists may also have an entry of its own: it is then one device in Home Assistant, owned by one entry at a time, to which both add what only they can tell (see [Device registry](#device-registry)).

The code is split in two layers that never mix:

| Layer | Location | Depends on | Role |
| --- | --- | --- | --- |
| Client | `custom_components/tapo_kasa/client/` | asyncio, aiohttp, cryptography, defusedxml | Identifies a device, logs in, sends requests in the device's dialect, refreshes its readings, follows the children of a hub, reads their trigger logs, speaks the media port, ONVIF and the ring datagrams, and serves the live video again on the machine of Home Assistant. Imports nothing from Home Assistant, so it can be tested alone. |
| Home Assistant | `custom_components/tapo_kasa/*.py` | Home Assistant and the client package | Config flow, coordinators, entities, events, actions, repairs, diagnostics, media source. Translates client failures into translated Home Assistant exceptions. |

The flow of control is always the same:

```text
config entry ──► async_setup_entry (__init__.py)
                    │  async_connect (client/device.py) ── transport (KLAP / AES / passthrough / TPAP)
                    ▼
              TapoKasaDevice (root) ── children (TapoKasaDevice per paired device, sharing the root's protocol)
                    │                       │
        TapoKasaHubCoordinator       TapoKasaCoordinator (child, created and removed by the hub)
        (root that is a hub), else
        TapoKasaCoordinator (root)
                    │  async_refresh → TapoKasaSnapshot(info, values{query.key → result})
                    ▼
   entities (one TapoKasaEntityDescription per value, bound to a TapoKasaQuery + path)
                    │  write: TapoKasaRequest → device.async_call / async_native → refresh
```

Beside the coordinators, an entry may run up to seven background services: the relay of the live video (`relay.py`), the ONVIF event manager (`events.py`), the trigger log poller of a hub (`hub_events.py`), the search of the network for the cameras a hub lists (`discovery.py`), the clock synchronisation (`clock.py`), the registration with the process-wide ring listener (`rings.py`) and the media service shared by the camera, media player and media source (`TapoKasaMedia` in `media.py`, held by the coordinator of the root).

### Device kinds and what the integration supports

The client classifies every device into a `TapoKasaDeviceKind` (`client/models.py`). The kind decides which reads of the catalogue are sent and therefore which entities exist. The kinds come from two dialects (`TapoKasaDialect`): the *camera* dialect, spoken by cameras, doorbells and camera hubs over HTTPS, and the *smart* dialect, spoken by chimes, smart hubs and the sub-GHz devices paired with a hub.

| Kind | Devices | Reached |
| --- | --- | --- |
| `camera`, `doorbell` (`LENSED_KINDS`) | Tapo cameras and doorbells | Directly, or through a camera hub |
| `hub` (`HUB_KINDS`) | Camera hubs (H200, H500) and smart hubs (H100, H110, KH100) | Directly |
| `chime` (`CHIME_KINDS`) | Chimes (D100C) | Directly |
| `motion_sensor`, `contact_sensor`, `leak_sensor`, `climate_sensor`, `button`, `switch`, `thermostat` | Sub-GHz devices of the categories `subg.trigger.motion-sensor`, `subg.trigger.contact-sensor`, `subg.trigger.water-leak-sensor`, `subg.trigger.temp-hmdt-sensor`, `subg.trigger.button`, `subg.plugswitch.switch`, `subg.trv` (`_CATEGORY_KINDS`, `category_kind`) | Through a hub |
| `accessory` | Any other `subg.*` category: registered as a device with the readings every sub-GHz device shares | Through a hub |

`SUB_GHZ_KINDS` gathers the last eight kinds; `CAMERA_CATEGORIES` (`camera`, `ipcamera`) are the categories under which a hub lists a camera or doorbell. A child listed under a category that is neither a camera nor `subg.*` is skipped (it appears in the diagnostics only).

| Device type | Dialect | Transport (`TapoKasaEncryption`) | Kind | Status |
| --- | --- | --- | --- | --- |
| Tapo cameras (pan/tilt, fixed, battery, floodlight, dual-lens, baby monitors) | camera | `passthrough` or `tpap` | `camera` | Supported ([cameras](../devices/cameras/README.md)) |
| Tapo doorbells | camera | `passthrough` or `tpap` | `doorbell` | Supported ([doorbells](../devices/doorbells.md)) |
| Camera hubs (H200, H500) and the devices paired with them | camera | `passthrough` or `tpap` | `hub`, children `camera` / `doorbell` or a sub-GHz kind | Supported ([camera hubs](../devices/camera-hubs.md)) |
| Smart hubs (H100, H110, KH100) and their sub-GHz children | smart | `klap`, `aes` or `tpap` | `hub`, children of a sub-GHz kind | Supported ([hubs](../devices/hubs.md), [hub children](../devices/hub-children.md)); the infrared functions of the H110 are not driven ([IR hubs](../devices/ir-hubs.md)) |
| Chimes (D100C) | smart | `klap`, `aes` or `tpap` | `chime` | Supported ([chimes](../devices/chimes.md)) |
| Plugs, switches, strips, bulbs and light strips | smart | `klap`, `aes` or `tpap` | none: `device_kind` raises `TapoKasaUnsupportedError` | Not supported ([plugs and switches](../devices/plugs-and-switches.md), [lighting](../devices/lighting.md)) |
| Smart locks (`SMART.TAPOLOCK`) | smart | none | none | Not supported: refused by `device_kind` (smart-dialect family that is neither a hub nor a chime) ([locks](../devices/locks.md)) |
| First-generation Kasa devices (IOT family) | none | none | none | Not supported: a device that answers the legacy probe on port 9999 is refused by the probe with the scheme `xor`; the XOR protocol is never spoken |
| Robot vacuums (`SMART.TAPOROBOVAC`) | none | none | none | Not supported: listed in `_UNDRIVEN_FAMILIES` of `client/probe.py` ([robot vacuums](../devices/robot-vacuums.md)) |

`device_kind(device_type, dialect, model)` decides the kind of a device reached directly, and of a camera or doorbell a hub lists: a family ending with `HUB` is a hub in either dialect; in the smart dialect any other family must contain `CHIME`, else `TapoKasaUnsupportedError` (no scheme) is raised; in the camera dialect a family containing `DOORBELL`, or the model of a doorbell ([rule](../devices/doorbells.md#telling-a-doorbell-from-a-camera)), is a doorbell and anything else a camera.

## Package layout

| Path | Role |
| --- | --- |
| `manifest.json` | Domain `tapo_kasa`, name "Tapo / Kasa", version, `config_flow: true`, dependencies `ffmpeg`, `http`, `media_source`, `network` (broadcast addresses and adapters of the camera search), `stream`, requirement `defusedxml>=0.7.1`, DHCP matchers (host names `c[0-9][0-9][0-9]*_*`, `d[0-9][0-9][0-9]*_*`, `tc[0-9][0-9]*_*`, `td[0-9][0-9]*_*`, `h[2-9][0-9][0-9]*_*`, host name `h1*` with each of the MAC prefixes `3C52A1`, `9CA2F4` and `186945`, host name `kh1*` with each of the MAC prefixes `F0A731`, `A842A1` and `0CEF15`, and `registered_devices: true`). |
| `__init__.py` | Setup of the integration (actions, removals a power cut left half stored) and of an entry, unload, removal and hand-over of its devices, deletion of a device by the user, platform list `_PLATFORMS`, login scheme and compatibility repair issues. |
| `identity.py` | Pure functions of the identity of a product: MAC identifier, accepted address, link identifier, product key. Imports only the MAC address formatting of Home Assistant. |
| `const.py` | Domain, entry data keys, option, action parameters, sensitivity table, polling intervals, child list limits, entities only the list of cameras apart feeds (`APART_MEMBERS`), key of the unpair button (`UNPAIR`), trigger poller timings, dispatcher signals. Imports nothing from Home Assistant nor from the client package. |
| `failures.py` | Client errors as translated errors (`error_translation`, `translation`, `TapoKasaTranslation`) and what a failure calls for (`credentials_refused`, `lockout_delay`, `lockout_minutes`, `retry_delay`, `transient`). Imports nothing from Home Assistant. |
| `issues.py` | The repair issues of the entry and of its devices (`TapoKasaIssue`, `entry_scope`, `issue_id`, `async_raise_issue`, `async_raise_lockout_issue`, `async_clear_issue`, `async_clear_device_issues`), those that have a fix flow (`FIXABLE_ISSUES`) and the outage of a root device (`async_follow_reachability`). |
| `disabled_sensors.py` | Follow-up of the detection sensors left disabled while their detection is on (`async_follow_disabled_sensors`), which feeds their repair issue, and what becomes of that issue when the entry receives no detection (`async_leave_disabled_sensors`). |
| `repairs.py` | Fix flow of that issue (`TapoKasaDisabledSensorsFlow`), the only one of the integration. |
| `media.py` | Media sessions of the devices of an entry (`TapoKasaMedia`, `TapoKasaDeviceMedia`). |
| `relay.py` | Relay of the live video of an entry (`async_start_relay`) and what the log tells of its troubles. |
| `coordinator.py` | What every coordinator does (`TapoKasaCoordinator`): refresh, failures, media service of its device, memory card, firmware and power source follow-up, identity shown on the registry device. `TapoKasaRuntimeData`, `TapoKasaConfigEntry`, `TapoKasaTriggerPoller` and `TapoKasaSearchState` (protocols of the trigger log poller and of the camera search), and the helpers `entry_key`, `async_make_known`, `memory_card`, `card_inserted`, `read_in_full`, `listed_in_full`. |
| `products.py` | Which config entries and registry devices stand for a product, and which entry owns its device. Reads the config entries and the device registry alone, writes nothing. |
| `record.py` | Stored record of the cameras and doorbells a hub lists, and the keys of the products whose entities it still has to sort out (`TapoKasaRecord`). |
| `listing.py` | What each connected hub lists, shows and leaves to another one (`TapoKasaHubListing`), the key of each child, and the questions other entries ask of it. |
| `roots.py` | Coordinators of the devices the connected entries reach directly, by entry, through which an entry finds the coordinators of another one. |
| `handover.py` | Registry entities of a product as it changes hands: parking, claim, gift to a hub. |
| `placement.py` | The registry device of a product: created, moved, identified and linked by one helper (`async_place_device`), with a single write path (`async_apply_placement`). |
| `sweep.py` | Removal of the entities of a product that nothing provides any more (`async_sweep`). |
| `hub.py` | Coordinator of a hub (`TapoKasaHubCoordinator`): the relay, which brings the coordinators and registry devices of the listed devices in line, their adoption, their removal and the pace of new ones. |
| `discovery.py` | Search of the network for the cameras a hub lists (`TapoKasaCameraSearch`, `async_setup_discovery`, see [Camera search](#camera-search)). |
| `entity.py` | Base entity `TapoKasaEntity`, descriptions `TapoKasaEntityDescription`, `TapoKasaWriteEntityDescription` and `TapoKasaEventEntityDescription`, `async_track_entities`, snapshot helpers shared by platforms, `async_execute`, `async_read`. |
| `binary_sensor.py`, `button.py`, `camera.py`, `climate.py`, `event.py`, `light.py`, `media_player.py`, `number.py`, `select.py`, `sensor.py`, `siren.py`, `switch.py`, `update.py` | One entity platform each, all listed in `_PLATFORMS`. |
| `config_flow.py` | User, DHCP, integration discovery, reauth and reconfigure steps, options flow. |
| `events.py` | ONVIF event manager `TapoKasaEventManager`, the protocol `TapoKasaEventRoot` of the coordinator it follows, the state the diagnostics show (`TapoKasaEventState`), its repair issues, `onvif_factory`. |
| `hub_events.py` | Trigger log poller of a hub (`TapoKasaHubEvents`), `hub_time`. |
| `rings.py` | Registration of an entry's doorbells with the process-wide ring listener, ring dispatch signal. |
| `clock.py` | Hourly check of the clock, set when it is off (`time_sync` option): ONVIF for a camera, `set_device_time` for a smart hub; helper used by the clock buttons. |
| `retry.py` | Waits between the attempts of `events.py` and `clock.py` (`TapoKasaRetry`): growing delays, which the recovery of the device ends and starts again. |
| `services.py`, `services.yaml` | Actions `save_preset`, `delete_preset`, `set_record_plan` (entity actions of the camera platform). |
| `media_source.py` | Media source that browses the recordings of the memory cards. |
| `media_view.py` | Authenticated HTTP view that downloads, remuxes to MP4 and caches recordings and thumbnails. |
| `diagnostics.py` | Config entry diagnostics with redaction. |
| `translations/*.json` | Translations: config and options flows, entity names and states, exceptions, issues, actions, selectors. `translations/en.json` holds the English texts, which the other languages follow key by key; 27 languages are shipped. There is no `strings.json`, which only Home Assistant itself compiles. |
| `icons.json` | Icons per entity translation key (with `state` variants) and per action. |
| `quality_scale.yaml` | Status of every quality scale rule; every rule is `done` except `docs-conditions` and `docs-triggers` (exempt). |
| `brand/` | `icon.png`, `icon@2x.png`, `logo.png`, `logo@2x.png`. |
| `client/__init__.py` | Public names of the client package. Importing it imports the four transport modules, which registers them. |
| `client/const.py` | Ports, time limits, child list bound, error codes and the code sets the client reacts to. |
| `client/errors.py` | Exception hierarchy rooted at `TapoKasaError`, and `refusal`, which picks the class of a refused method from its code. |
| `client/models.py` | Enumerations and frozen dataclasses passed between layers (`TapoKasaConnection`, `TapoKasaDeviceInfo`, `TapoKasaQuery`, `TapoKasaRequest`, `TapoKasaSnapshot`, child lists, trigger logs...). |
| `client/crypto.py` | Digest and AES-128-CBC helpers. |
| `client/challenge.py` | HTTP digest logins of the media service and of the video streams: reading of a challenge, choice of the strongest one, header that answers it. |
| `client/http.py` | `async_post`, the only place that touches the aiohttp session; JSON encoding and decoding. |
| `client/transport.py` | Abstract `TapoKasaTransport`, transport registry, `create_transport`, the login guard (no login after refused credentials, memory of suspended logins shared by every transport and identification), login requests, session lifetime helpers. |
| `client/klap.py` | KLAP transport (versions 1 and 2). |
| `client/aes.py` | AES transport: RSA key exchange and AES-128-CBC channel over plain HTTP. |
| `client/passthrough.py` | Camera HTTPS control channel: digest login with `securePassthrough` envelope, or plain-hash login. |
| `client/tpap.py`, `client/spake2p.py` | TPAP transport: SPAKE2+ (P-256, RFC 9383 prover role) login and AES-128-CCM frames, for the camera and the smart dialects. |
| `client/probe.py` | Credential-free identification of a host and choice of its `TapoKasaConnection`; parameters of a device identified again, never weaker than the known ones (`renewed_connection`); search of a network for the devices that answer the same datagram (`async_announcements`). |
| `client/protocol.py` | Request layer `TapoKasaProtocol` and its priority gate `TapoKasaGate`: dialect rules, batches, child relay, retries, paged lists, native verbs. |
| `client/catalog.py` | Read catalogue (every `TapoKasaQuery`), write request builders, snapshot accessors. |
| `client/device.py` | Device layer: `async_connect`, `TapoKasaDevice`, `device_kind`, refresh with backoff, children of hubs, pairing. |
| `client/triggers.py` | `TapoKasaTriggerTracker`: decides from the pages of a trigger log which entries are new. |
| `client/unknown.py` | `log_unknown`: one debug line per value a device sends that the client does not know, in a bounded cache. |
| `client/recordings.py` | Listing of the days and recordings of a memory card (`TapoKasaRecordings`). |
| `client/media.py` | Media session on TCP 8800 (`TapoKasaMediaSession`): snapshot, thumbnail, download, live, talk. |
| `client/mpegts.py` | MPEG-TS helpers: G.711 audio extraction, talk stream packetisation. |
| `client/stream.py` | RTSP stream paths (`TapoKasaStream`) and `rtsp_url`. |
| `client/rtsp.py` | RTSP messages, cut out of a connection that also carries packets, and the descriptions of streams. |
| `client/rtp.py` | Numbers and times of the video packets, and the [lead-in](../protocols/media.md#lead-in); computes only. |
| `client/rtsp_session.py` | One RTSP session with the device (`TapoKasaRtspSession`). |
| `client/rtsp_feed.py` | One stream shared by its readers (`TapoKasaRtspFeed`): latest group, other tries, end. |
| `client/rtsp_player.py` | What a reader of each address is given: the group it begins with, the lead-in, the reports that make it wait (`TapoKasaLivePlayer`, `TapoKasaSegmentsPlayer`). |
| `client/rtsp_relay.py` | Local server of the streams and their addresses (`TapoKasaRelay`). |
| `client/onvif.py` | ONVIF client: device clock, pull-point events, topic table `ONVIF_TOPICS`. |
| `client/ring.py` | Process-wide UDP listener on port 20005 (`TapoKasaRingListener`). |

The protocols are documented on the wire in [discovery](../protocols/discovery.md), [transports](../protocols/transports.md), [camera channel](../protocols/camera-channel.md), [TPAP](../protocols/tpap.md), [requests](../protocols/requests.md), [media](../protocols/media.md) and [events](../protocols/events.md). This document only describes how the code is organised around them.

## Client package

### Design rules

- No Home Assistant import anywhere under `client/`. The HTTP session is always handed in (`ClientSession` parameters); the client never creates, configures or closes one.
- Every exception derives from `TapoKasaError` and renders a fixed text chosen by its class; nothing received from a device or typed by the user is ever placed in an exception text. Data a caller needs is carried in attributes (`code`, `method`, `seconds`, `scheme`).
- Nothing secret is logged: `client/http.py` logs only the host, the first path segment cut at its first `=` (camera session tokens live in the path), the HTTP status and the duration. Values a device sends that the client does not know (states, categories, event names) are logged once each at debug level through `log_unknown` (`client/unknown.py`), which remembers the last `_REMEMBERED` (64) messages for the whole process and cuts every value to `_SHOWN` (40) characters.
- All dataclasses are frozen with slots and keyword-only fields. `TapoKasaRequest` and `TapoKasaQuery` use `eq=False`, so they compare by identity and serve as dictionary keys even though they hold a parameter object.
- Device answers are read defensively: `as_object` turns anything that is not a JSON object into `{}`, `as_objects` keeps only the objects of a list, `as_text` keeps only a string, `TapoKasaSnapshot.get` returns `None` as soon as a path step is missing.
- No answer can make the client keep an unbounded amount of data: a child list holds at most `MAX_CHILDREN` (256) entries, pages and gathered trigger log entries are bounded, names, models, families and versions, the firmware versions offered included, are cut to `LABEL_LENGTH` (128) characters (`as_label` in `client/models.py`), while identifiers are read whole, since a cut one would name another device.

### Constants and error codes

`client/const.py` holds the values shared by the client modules:

| Constant | Value | Use |
| --- | --- | --- |
| `DEFAULT_TIMEOUT` | `10.0` s | Limit of one HTTP exchange, body included. |
| `DEFAULT_RETRIES` | `1` | Attempts the request layer adds to the first one for a read. |
| `RETRY_PAUSE` | `1.0` s | Pause before an attempt on a new session. |
| `CONNECTION_PAUSE` | `0.25` s | Pause before a read is sent again on the same session after its connection broke or a busy device answered a server error. |
| `SLOW_READ_TIMEOUT` | `4.0` s | Time limit of a slow read of a hub (a read relayed to a device that may be asleep); below the 5 s state poll of a hub. |
| `LOCKOUT_DELAY` | `1800` s | Time during which no login is sent to a device that suspended its logins without telling for how long, the half hour such a suspension lasts on the devices that tell it. The lockout the client raises for such a device carries these seconds, or the seconds left of the suspension already remembered (`suspend`), so the Home Assistant layer waits as long before it tries the device again, and its repair issue tells the same minutes; it falls back on the same constant for a lockout that tells no duration (`_lockout_seconds` in `failures.py`). The one constant of this delay. |
| `LIFETIME_COOKIE`, `DEFAULT_SESSION_LIFETIME`, `SESSION_RENEWAL_MARGIN` | `TIMEOUT`, `86400` s, `1200` s | Cookie announcing the lifetime of a KLAP or AES session, the lifetime used when none is announced (also the longest accepted), and the margin taken off it (a lifetime shorter than twice the margin is halved instead). |
| `CAMERA_PORT` | `443` | HTTPS control channel of cameras, doorbells, camera hubs. |
| `KLAP_PORT`, `KLAP_HTTPS_PORT` | `80`, `4433` | KLAP (and AES) over HTTP, KLAP over HTTPS. |
| `AUTOMATIC_PORTS` | `{443, 80, 4433}` | Ports the probe finds by itself; a stored port in this set is not passed back to the probe. |
| `HIGHEST_PORT` | `65535` | Highest port the config flow accepts. |
| `ONVIF_PORT` | `2020` | ONVIF service. |
| `MEDIA_PORT` | `8800` | Media service. |
| `SECURE_GENERATION` | `3` | First camera login generation that speaks the challenge/digest login. |
| `KEY_ERROR_CODE`, `METHOD_BATCH`, `METHOD_LOGIN` | `error_code`, `multipleRequest`, `login` | Member of the error code, batch envelope and login method. |
| `MAX_CHILDREN` | `256` | Most devices a hub is taken to pair (the largest hubs take 64); a list holding or announcing more is incomplete and read no further. |
| `SHADOW_TYPE` | `password_shadow` | Extra derivation by which a TPAP device announces that it keeps a shadow form of the password. |
| `APP_HEADERS` | `requestByApp: true`, `User-Agent: Tapo CameraClient Android` | Headers some camera firmware insists on. |
| `CODE_MISSING`, `CODE_NOT_QUERIED` | `-100000`, `-100001` | Client-side codes for an answer without an integer code and for a method left unanswered. |
| `RETRYABLE_CODES` | `9999, 1112, 1002, -1001, -40401, -40413, -1, -40421, -40210, -2402` | Failures a new session can clear. |
| `METHOD_CODES` | `-1002, -40106` | A method the device does not have. |
| `INVALID_PARAMS_CODES` | `-1008, -40209, -40210` | Parameters the device refuses. |
| `RELAY_METHOD_CODES`, `RELAY_INVALID_PARAMS_CODES` | `METHOD_CODES` with `-1001, -50021, -40210, 40210`; `-1008, -40209` | The same, in the answer of a relayed method, where a hub also answers for a model it does not relay to. |
| `FAILURE_CODES` | `-1301, 40108` | A relayed method the child failed to run, or a device that timed out. |
| `RATE_CODES` | `-40109` | The same request came less than a second before: nothing ran. |
| `UNSUPPORTED_CODES` | `METHOD_CODES`, `INVALID_PARAMS_CODES` and `-1001` | Codes a device answers for a method or parameter it lacks. |
| `SESSION_CODES` | `RETRYABLE_CODES - UNSUPPORTED_CODES` | Codes that can only mean a lost session. |
| `AUTH_CODES` | `-1501, 1111, 1100, 1003, -1005, -40412, -2203` | Refused credentials: never retried. |
| `LOCKOUT_CODES` | `-40404, -2101` | Logins suspended after too many failures (camera login and TPAP login). |
| `USERNAME_CODES` | `-40411, -60502` | User name refused by the camera login. |
| Named codes | `CODE_SESSION_TIMEOUT 9999`, `CODE_SESSION_EXPIRED -40401`, `CODE_INVALID_NONCE -40413`, `CODE_MISSING_PARAMS -40211`, `CODE_COMMON_FAILED -1`, `CODE_TOKEN_INVALID -40421`, `CODE_JSON_DECODE_FAILED -1003`, `CODE_DEVICE_BLOCKED -40404`, `CODE_REPEATED_REQUEST -40109`, `CODE_DEVICE_TIMEOUT 40108`, `CODE_UNKNOWN_METHOD -1002`, `CODE_UNSPECIFIC -1001`, `CODE_METHOD_NOT_SUPPORTED -40106`, `CODE_INVALID_PARAMS -1008`, `CODE_INVALID_ARGUMENTS -40209`, `CODE_PROTOCOL_FORMAT -40210`, `CODE_CHILD_UNSUPPORTED -50021`, `CODE_CHILD_FAILED -1301`, `CODE_ATTEMPTS_EXCEEDED -2101`, `CODE_TPAP_CREDENTIALS -2203`, `CODE_UNKNOWN_CREDENTIALS 1003`, `CODE_TPAP_SESSION -2402`, `CODE_MOTOR_BUSY -64303` | Codes the client reacts to by name. |

The full code list with meanings is in [requests](../protocols/requests.md).

### Data model

`client/models.py` defines the values passed between layers.

| Type | Kind | Content |
| --- | --- | --- |
| `JsonObject` | type alias | `dict[str, Any]`. `as_text`, `as_label` (a text that is not empty, cut to `LABEL_LENGTH`), `as_object`, `as_objects` read untrusted members. `collect_entries(items, entries, ids)` adds the entries of a list of devices a hub answered to those read and tells whether they were sound: an entry that names a device already in `ids` is dropped, so that the first entry of a device listed twice stands for it, an object whose `device_id` is no text is kept for the device layer to reject, an element that is not an object is dropped, and each of these three makes the items unsound. |
| `TapoKasaEncryption` | `StrEnum` | `passthrough`, `tpap`, `klap`, `aes`. Stored in the config entry, never renamed. |
| `TapoKasaDialect` | `StrEnum` | `camera`, `smart`. Stored in the config entry. |
| `TapoKasaDeviceKind` | `StrEnum` | The twelve kinds of [Device kinds](#device-kinds-and-what-the-integration-supports); kind sets `LENSED_KINDS`, `HUB_KINDS`, `CHIME_KINDS`, `MOTION_SENSOR_KINDS`, `CONTACT_SENSOR_KINDS`, `LEAK_SENSOR_KINDS`, `CLIMATE_SENSOR_KINDS`, `BUTTON_KINDS`, `SWITCH_KINDS`, `THERMOSTAT_KINDS`, `SUB_GHZ_KINDS`; `category_kind(category)`. |
| `TapoKasaAlarmVolume` | `StrEnum` | `mute`, `low`, `normal`, `high`: volume of the siren of a smart hub. |
| `TapoKasaTemperatureUnit` | `StrEnum` | `celsius`, `fahrenheit`. |
| `TapoKasaLeakStatus` | `StrEnum` | `normal`, `water_leak`, `water_dry`. |
| `TapoKasaTrvState` | `StrEnum` | `heating`, `shutdown` (summer mode), `hold_on`, `progress_calibration`, `device_error`, `low_battery`: members of `trv_states`. |
| `TapoKasaPriority` | `IntEnum` | `WRITE` 0, `EVENT` 1, `STATE` 2, `SLOW` 3: order in which the gate serves waiting queries. |
| `TapoKasaCredentials` | dataclass | `username`, `password` (excluded from `repr`). |
| `TapoKasaConnection` | dataclass | `host`, `port`, `encryption`, `dialect`, `https`, `login_version` (`int` or `None`). `as_dict()` and `from_dict()` convert to and from the JSON stored in the entry. `exposes_password` tells whether the login may hand a reusable form of the password to whatever answers in place of the device: `aes`, and `passthrough` below login version 3 or with an unknown one. |
| `TapoKasaAnnouncement` | dataclass (`client/probe.py`) | A device that answered a search of the network: `host` (source address of the answer), `mac`, `model` (or `None`), `device_type`. |
| `TapoKasaSearchResult` | dataclass (`client/probe.py`) | `announcements` (MAC address → `TapoKasaAnnouncement`) and `swept` (a datagram of the sweep left). |
| `TapoKasaDeviceInfo` | dataclass | `device_id`, `mac` (lower case, colon separated or empty), `model`, `name`, `device_type` (family such as `SMART.IPCAMERA`), `kind`, `dialect`, `hw_version`, `sw_version`, `parent_id` (hub id for a child), `category` (category the hub lists a child under), `battery_powered`, `components` (name → negotiated version). Properties `lensed` (kind in `LENSED_KINDS`) and `streams` (lensed and not battery powered: serves RTSP and ONVIF). |
| `TapoKasaRequest` | dataclass, identity equality | `method`, `params`. |
| `TapoKasaQuery` | dataclass, identity equality | One read of the catalogue: `key`, `method`, `params`, `component`, `alternatives`, `ungated`, `kinds`, `children`, `root`, `interval`; `negotiated(info)`. See [Query catalogue](#query-catalogue). |
| `TapoKasaSnapshot` | dataclass | `info` (`TapoKasaDeviceInfo`) and `values` (query key → normalised result). `get(query, *path)` walks the result. |
| `TapoKasaChildList` | dataclass | `entries`, `complete`: a child list and whether it was read in full. |
| `TapoKasaChildChanges` | dataclass, generic | `added`, `removed`, `complete`: what a refresh of a hub changed in its children. |
| `TapoKasaListState` | dataclass | `complete`, `incomplete_in_row`, `pending_removal`: state of the child list of a hub, for the diagnostics. |
| `TapoKasaBackoff` | dataclass | `failures`, `retry_in`: hold of a refused read, for the diagnostics. |
| `TapoKasaTriggerLog`, `TapoKasaTriggerPage`, `TapoKasaTriggerFeed` | dataclasses | One trigger log entry (`log_id`, `event`, `timestamp`, `params`); one page (`logs`, `newest`, `total`); what a tracker gives back (`events` to fire, `page_back_from` the identifier of the next page to read, or `None`). |

### Exception hierarchy

`client/errors.py`:

```text
TapoKasaError                          "Request to the device failed"
├── TapoKasaConnectionError            unreachable, refused or reset connection
│   ├── TapoKasaRefusedError           connection the device refused to open (nothing was sent)
│   ├── TapoKasaTimeoutError           also a built-in TimeoutError
│   ├── TapoKasaOtherDeviceError       another device answers at the address of the device
│   ├── TapoKasaStreamBusyError        video stream not served to one more viewer
│   ├── TapoKasaStreamLockedError      video served to nobody for a while, after refused logins
│   └── TapoKasaNoPictureError         video stream open, without a picture
├── TapoKasaResponseError              unexpected HTTP status, undecodable answer
│   └── TapoKasaOnvifSubscriptionError (client/onvif.py) subscription no longer served
├── TapoKasaDeviceError(code, method)  request refused with an error code
│   ├── TapoKasaRetryableError         lost session: a new session and another attempt may help
│   │   ├── TapoKasaSessionLostError   request turned down for its session, before it ran
│   │   │   └── TapoKasaCrossedLoginError login another one crossed, before the request was sent
│   │   └── TapoKasaRateError          the same request came less than a second before
│   ├── TapoKasaMethodError            the device (or the relayed child) does not have the method
│   ├── TapoKasaInvalidParamsError     the device refuses the parameters
│   ├── TapoKasaChildFailureError      the child failed to run a relayed method, or timed out
│   ├── TapoKasaAuthError              credentials refused
│   │   └── TapoKasaLockoutError(seconds) logins suspended by the device
│   └── TapoKasaChildOfflineError      write to a hub child the hub reports out of reach
├── TapoKasaDroppedError               request dropped before it was sent: turn of a slow read come too late, or connection closed
├── TapoKasaCompatibilityError         the device turns local applications away (third-party compatibility off)
└── TapoKasaUnsupportedError(scheme)   family or login scheme not handled
```

`refusal(code, method, *, relayed)` returns the `TapoKasaDeviceError` subclass a code calls for: `METHOD_CODES` (or `RELAY_METHOD_CODES` for a relayed method) give `TapoKasaMethodError`, `INVALID_PARAMS_CODES` (or `RELAY_INVALID_PARAMS_CODES`) `TapoKasaInvalidParamsError`, `FAILURE_CODES` `TapoKasaChildFailureError`, `RATE_CODES` `TapoKasaRateError`, any other code the base class. The Home Assistant layer maps the classes to translation keys in `error_translation` (`failures.py`), see [Error translation](#error-translation).

### HTTP helper

`async_post` in `client/http.py` is the single function that posts to a device; every transport, the probe and the ONVIF client use it. It:

- sends either raw bytes or a JSON object encoded by `encode_json` (compact separators, the exact bytes over which signatures are computed);
- uses a TLS context built once by `_tls_context`: no certificate or host name verification (devices present self-signed certificates), default ciphers plus `_LEGACY_CIPHERS` (static RSA and SHA-1 suites some firmware needs);
- bypasses the session cookie jar: it clears the jar for the host, writes the `Cookie` header itself and returns the cookies an answer sets, parsed from the raw `Set-Cookie` headers (`_cookies`);
- enforces `DEFAULT_TIMEOUT` around the whole exchange with `asyncio.timeout`, the session's own limits being switched off (`_NO_LIMITS`) because aiohttp's timeout errors quote the URL, which contains session tokens;
- refuses bodies larger than `_MAX_BODY` (4 MiB) and never follows redirects;
- sends a request with `pooled=False` on a connection of its own: it adds `Connection: close` and goes through the `_unpooled` middleware, whose answer class marks the connection to be closed before the head of the answer is read, so the session closes it once the answer is read; every request of the camera dialect is sent that way (`_pooled` of the transport, and the first camera login request of the probe), and so is every ONVIF request;
- maps failures: `TimeoutError` → `TapoKasaTimeoutError`, a connection the host refused to open (`ConnectionRefusedError`, also as the `os_error` of a `ClientConnectorError`, `_refused`) → `TapoKasaRefusedError`, any other connection failure or `OSError`/`ValueError` → `TapoKasaConnectionError`, `ClientResponseError` → `TapoKasaResponseError` without chaining (its text quotes the URL), other `ClientError` → `TapoKasaResponseError`;
- returns a `TapoKasaHttpResponse` (`status`, `body`, `cookies`, `json()`); an HTTP status is never an error at this level.

`decode_json` raises `TapoKasaResponseError` for invalid JSON, nesting deeper than 64 levels or a non-object. What it returns can always be stored by Home Assistant, which writes its registries and config entries as UTF-8 JSON with 64-bit integers, and could not save a whole file for one value beyond that: an integer outside −2^63 to 2^64 − 1, or written with more than 20 characters, is read as a floating point number (`_integer`), and half of a surrogate pair, which a name cut in the middle of an emoji holds, becomes U+FFFD (`_writable`).

### Cryptographic primitives

`client/crypto.py` provides `digest`, `sha256_digest`, `md5_hex`, `sha1_hex`, `sha256_hex` (with an `upper` flag), `aes_cbc_encrypt` / `aes_cbc_decrypt` (AES-128-CBC with PKCS#7) and the RSA helpers of the AES transport (`rsa_private_key`, `rsa_public_pem`, `rsa_decrypt`). MD5 and SHA-1 are created with `usedforsecurity=False` because the devices impose them as identifiers. `client/spake2p.py` implements P-256 point arithmetic and the RFC 9383 prover side of SPAKE2+, plus the device-specific derivations (`shadow_credential`, `derive_verifiers`, `login_context`, `channel_keys`, `sha256_crypt`).

### Transports

`TapoKasaTransport` (`client/transport.py`) is the abstract session with one device. Its contract:

| Member | Contract |
| --- | --- |
| `async_send(request)` | Send one JSON request, open the session first when needed, return the decoded answer untouched (its `error_code` is for the caller). Only an envelope failure raises. A transport never repeats a request itself. |
| `reset()` | Forget the session without traffic; the next request logs in again. |
| `opened` | Session the next request goes out on, `None` when that request opens one: no session, or one whose lifetime is over (KLAP, AES and TPAP). Two sessions are never the same object, so a caller that keeps one can tell whether requests still go out on it. |
| `connection`, `proven` | Parameters known of the device, and the same as the login of the open session proved them. They only differ for the passthrough transport: an encrypted session, which only the challenge opens, proves login version 3 at least, whatever the identification announced. |
| `async_close()` | Forget the session for good (the HTTP session stays open). |
| `media_hash` | Upper-case password hash accepted at login, which the media service needs; `None` for KLAP and AES and before any login. |
| `_async_login_step(params, headers)` | Shared by the camera and TPAP transports: posts `{"method": "login", "params": ...}` to the root of the device through `async_login_request`, which raises the lockout of a suspension already known without any traffic, and detects a new one in the reply (`lockout_of`: a `LOCKOUT_CODES` member among `login_codes(reply)` or a positive `sec_left` or `lockedMinute`, capped at `_MAX_LOCKOUT` 86400 s, 0 when no duration is told) before raising `TapoKasaLockoutError`. |
| `_async_logged_in(login)` | The guard every login of a scheme runs through (KLAP handshake, AES key exchange and login, camera login, TPAP login). Once the credentials were refused (`_refusal`), it raises a new `TapoKasaAuthError` of the same code and method without any traffic; while the device suspends its logins, the lockout with the seconds left. A refusal or a lockout the login meets is noted (`note_refusal`), then raised as noted: a lockout without a duration gives way to the one `suspend` returns, with the seconds left of the suspension. |
| `note_refusal(err)` | Takes note of a refusal: a `TapoKasaLockoutError` is remembered as a suspension of the device (`suspend`), any other `TapoKasaAuthError` keeps every later login of the transport from being sent (the first one is kept and logged at debug level). It returns the error to raise: the refusal itself, and for a lockout the one `suspend` returns, which tells the seconds left of the suspension remembered when the lockout met tells none. The request layer calls it for the refusals it reads in answers to requests. |
| `_lock` | `asyncio.Lock` held by subclasses around each exchange: counters and keys only make sense in order. |

Shared helpers: `session_renewal(cookies)` turns the `TIMEOUT` cookie into a renewal delay (`SESSION_RENEWAL_MARGIN` off, `DEFAULT_SESSION_LIFETIME` at most), `TapoKasaEnvelopeCipher` seals and opens a `securePassthrough` envelope, `spake_offer(reply)` extracts the SPAKE2+ offer from a discover answer (`DISCOVER_PARAMS`), `async_login_request` posts a login step (the probe sends its login requests through it too), `lockout_of` and `lockout_error` read a lockout from a reply. `suspend(session, origin, lockout)` and `suspension(session, origin)` keep the suspended logins in `_SUSPENSIONS`, a `WeakKeyDictionary` keyed by the HTTP session, then by the origin of the device: every transport, identification and config flow that shares the session of Home Assistant sees them. A suspension told without a duration lasts `LOCKOUT_DELAY` (1800 s) and is logged once at warning level ("A device suspended its logins without telling for how long, no login is sent to it for %s minutes"), the address of the device being logged at debug level only ("Device with suspended logins: %s"), since it may be a discovered host nobody asked to set up; one met while another is remembered leaves it unchanged. See [transports](../protocols/transports.md#login-guard-and-suspended-logins).

Each transport class registers itself with `@register_transport(TapoKasaEncryption.X)`; `create_transport(session, connection, credentials)` picks the class from `connection.encryption` and raises `TapoKasaUnsupportedError` for an unregistered scheme. Importing `client/__init__.py` imports the four modules and so fills the registry.

| Class | Module | Scheme | Used by | Summary |
| --- | --- | --- | --- | --- |
| `TapoKasaKlapTransport` | `client/klap.py` | `klap` | Chimes, smart hubs on KLAP firmware | Two-step handshake (`/app/handshake1`, `/app/handshake2`); the device's proof is checked against every candidate account (`_accounts`: configured account as typed and lower-cased, the setup password `_SETUP_PASSWORD`, `_BUILTIN_ACCOUNTS`) and both login versions (`_VERSIONS`, `_AUTH_DIGESTS`: v1 MD5/MD5, v2 SHA-1/SHA-256) without further traffic; session derived by `_KlapSession.derive` (AES-128 key, IV prefix, signature prefix, signed 32-bit counter; the session ends before the counter reaches 2^31, `_SEQUENCE_END`); requests posted to `/app/request?seq=N`, signed with SHA-256; lifetime from `session_renewal`. HTTP 403 on a handshake raises `TapoKasaCompatibilityError` (third-party compatibility off), a server error `TapoKasaConnectionError`; a first answer of the wrong size with status 200 (the web page of firmware that moved to the SPAKE2+ login) raises `TapoKasaUnsupportedError(scheme=tpap)`. HTTP 403 on a request means a forgotten session, which the device answers before it runs anything (`TapoKasaSessionLostError`), and a server error a device too busy to serve it (`TapoKasaConnectionError`); a counter drawn at its last value raises `TapoKasaSessionLostError` without sending the request. |
| `TapoKasaAesTransport` | `client/aes.py` | `aes` | Smart hubs on older firmware | Every exchange is a JSON post to `/app`. `handshake` carries the PEM public key of a process-wide 1024-bit RSA key pair (`_RSA_BITS`, generated once in a worker thread); the device answers an AES-128 key and vector encrypted under it and a session cookie (`TP_SESSIONID` or a `SESSIONID` variant, lifetime from `TIMEOUT`). `login_device` names the account by the SHA-1 digest of the user name and proves the password by its SHA-1 digest (Base64), or by the password itself for login version 1; the token it grants is named in every later address (`/app?token=...`). Requests travel as `securePassthrough` envelopes; some firmware answers in clear. A code of `SESSION_CODES` or `AUTH_CODES` at the top of the envelope (`_LOST_CODES`) forgets the whole session and raises `TapoKasaSessionLostError`, the device having run nothing; the user name is tried a second time trimmed and in lower case. The handshake refused with `1003` (firmware that moved to the SPAKE2+ login) raises `TapoKasaUnsupportedError(scheme=tpap)`. |
| `TapoKasaPassthroughTransport` | `client/passthrough.py` | `passthrough` | Cameras, doorbells, camera hubs on firmware with the digest or plain-hash login | Always HTTPS. First login request with `cnonce`, `encrypt_type: "3"`, `username`; a `-40413` challenge with `nonce` and `device_confirm` leads to `_async_secure_login` (checks the device proof against the SHA-256 then MD5 form, `_HASH_FORMS`, before sending `digest_passwd`; derives key and vector with labels `lsk`/`ivb`, tag key, sequence from `start_seq`; every request is wrapped in `securePassthrough` and signed with `Seq` and `Tapo_tag` headers); a `-40401` refusal that does not list `"3"` leads to the plain login with the upper-case MD5 hash (no envelope), which can be replayed and so is never sent to a device known to speak the secure login (`TapoKasaConnection.exposes_password`): one identified with login version 3 or above, or which opened an earlier session by the challenge (`proven`). `-40211` (missing parameters) to a login request raises `TapoKasaUnsupportedError(scheme=tpap)` at once, without any further request: firmware that turns the login down that way takes the SPAKE2+ login, and some refuse the discover request that would offer it. Requests go to `/stok=<token>/ds`, each on a connection of its own (`Connection: close`); HTTP 401/500 (`_LOST_STATUSES`), a `SESSION_CODES` code or an unreadable envelope forget the session (`_lost`): HTTP 401, a `SESSION_CODES` code at the top of an encrypted envelope and `-40401` in clear raise `TapoKasaSessionLostError` (the device ran nothing of the request), the others `TapoKasaRetryableError`. A session granted to a `user_group` other than `root` is refused. |
| `TapoKasaTpapTransport` | `client/tpap.py` | `tpap` | Cameras, camera hubs and smart hubs whose firmware only accepts the SPAKE2+ login | Once per transport, `discover` gives the offer: user name hash form (`user_hash_type` 1 → upper-case SHA-256 of `admin`, else MD5), TLS mode (`_TLS_MODES`: 0 plain HTTP, 1 HTTPS without certificate check; any other value is refused), port (1 to 65535), passcode kind (`pake` must offer 2, the account password, `_PAKE_PASSWORD`, and not 0, `_PAKE_DEFAULT`, setup mode); `dac` and `noc` only tell which certificates the device holds and take no part in the choice (`offered_channel`). A smart device that offers nothing is driven with `_SMART_OFFER` (plain HTTP on port 80, account password). Login is `pake_register` (cipher suite 1, `aes_128_ccm` only, `_CHANNEL_CIPHERS`) then `pake_share`, computed in a worker thread; a camera that refuses `pake_register` with `-40211` or `-40209` (`_TURNED_AWAY_CODES`) raises `TapoKasaCompatibilityError`, while a camera whose third-party compatibility setting is off takes the register and refuses every proof, which is reported as refused credentials; PBKDF2 iterations above `_MAX_ITERATIONS` (100 000) are refused before any computation. The passcode form (`_PASSCODE_FORMS`: MD5, then upper-case SHA-256 of the password; a smart device announcing `password_shadow` 4, `_PLAIN_SHADOW`, keeps the password unchanged) that worked is remembered, and later logins retry it twice with `_RELOGIN_PAUSE` (2 s). Frames are a 4-byte sequence number followed by AES-128-CCM ciphertext; every request travels as a `multipleRequest` batch of one; a frame that echoes the request or carries another sequence number is refused. A refusal in clear text is a lockout when `_suspends` reads one (`-40404`, or `-2101` with a positive `lockedMinute` or no attempts left), `TapoKasaSessionLostError` for HTTP 401 or a code of `_SESSION_CODES` (`RETRYABLE_CODES` with `-40420`, `-40418` and `-2101`), `TapoKasaDeviceError` otherwise; a server error without a code is a busy device (`TapoKasaConnectionError`). The requests of a camera go on a connection of their own each. Lifetime from `expired`, default 3600 s, at most 86400 s. `media_hash` is always the upper-case SHA-256 of the password. |

Not implemented: the legacy XOR protocol of the first Kasa generation. A device that answers the legacy probe is refused with `TapoKasaUnsupportedError(scheme="xor")`; the XOR protocol itself is never sent. See [transports](../protocols/transports.md), [camera channel](../protocols/camera-channel.md) and [TPAP](../protocols/tpap.md).

### Probe and transport selection

`async_probe(session, host, *, port=None, timeout=...)` in `client/probe.py` identifies a host without any credential and returns a `TapoKasaProbe` (`connection`, `mac`, `model`, `device_type`). It is used by the config flow and by `_async_connect` in `__init__.py` when a device announces another login scheme.

1. **UDP discovery** (`_async_discover`): one datagram (`_frame`: header `>BBHHBBII`, version 2, operation 1, flags `0x11`, CRC-32 over the datagram with the seed `0x5A6B7C8D` in the checksum field, payload carrying a 2048-bit RSA public key generated once in the executor by `_payload`) is sent to the host only on UDP 20002 and 20004 (`_DISCOVERY_PORTS`), repeated every `_DISCOVERY_INTERVAL` (0.7 s) within `_DISCOVERY_WINDOW` (2 s). The legacy probe of the first Kasa generation is sent alongside to UDP 9999 (`_LEGACY_PORT`): an answer there is refused at once with the scheme `xor`. The first answer whose JSON after the 16-byte header holds a `result` object wins.
2. **Interpretation** (`_identify`): requires `device_type` (family) and `mgt_encrypt_schm`. A device is a camera-dialect device when its family is in `CAMERA_FAMILIES` (`SMART.IPCAMERA`, `SMART.TAPODOORBELL`), or when it announces HTTPS with an `AES` or `TPAP` scheme (`_CAMERA_SCHEMES`): this is how a camera hub differs from a smart hub of the same `SMART.TAPOHUB` family. A camera takes `tpap` as soon as it offers SPAKE2+ (`tpap.pake` contains `_SPAKE_SUITE` 2), else `passthrough`. A smart-dialect device is driven with the scheme it announces (`_SMART_SCHEMES`: `AES` → `aes`, `KLAP` → `klap`, `TPAP` → `tpap`, with the `tpap_preferred` flag of the offer taken into account). Families not starting with `SMART`, `_UNDRIVEN_FAMILIES` (`SMART.TAPOROBOVAC`) and unknown schemes raise `TapoKasaUnsupportedError(scheme=...)`. Port: the caller's, else `tpap.port` for TPAP, else `mgt_encrypt_schm.http_port`, else 80 / 443 / 4433. For the smart dialect the login version is raised to at least 2.
3. **HTTP fallback** (`_HTTP_PROBES`) when UDP stays silent, in this order: `_async_probe_tpap` (the discover request of the SPAKE2+ login, which a C460 on firmware 1.2.2 counts towards its lockout and an L530 and an L920 do not; like the camera login request below, it goes through `async_login_request`: it is not sent to a device whose logins are known to be suspended, and a lockout in its reply is remembered), `_async_probe_klap` (16 random bytes to `/app/handshake1` on port 80; a 48-byte 200 answer is KLAP, `_KLAP_ANSWER_BYTES`), `_async_probe_aes` (an RSA handshake on the same port; login version `_AES_LOGIN_VERSION` 2 assumed), and last `_async_probe_camera` (the first camera login request, user `admin`, no password, on HTTPS 443: `-40413` or `-40401` give `passthrough` with the generation read from `result.data.encrypt_type`; `-40211` is followed by a discover request, and gives `tpap` with the SPAKE2+ settings it offers, or with the usual ones (`pake` `[2]`) when it offers none or refuses the request; the camera login requests of the probe go on a connection of their own each). MAC, model and family stay `None`. A host none of them reaches raises `TapoKasaConnectionError`; a host that answers unrecognisably raises `TapoKasaUnsupportedError`.

`async_probe_spake(session, known, *, port, timeout)` asks a device already identified the discover request alone, on the channel of its dialect: it is used before `async_probe` when a device that is not on `tpap` turns its login down for the SPAKE2+ login or turns local applications away, since such a device may keep announcing its older scheme over UDP.

**Search of a network.** `async_announcements(broadcasts, *, turn, hosts=(), sweep_turn=0, wanted=(), networks=())` sends the same datagram once to each broadcast address, then once to each host, from one unconnected socket, without the legacy probe, and returns a `TapoKasaSearchResult`. `read_announcement` reads an answer, `sweep_hosts(host, networks)` gives the hosts of the /24 network of a device that no broadcast reaches, and `read_model` accepts a text as a model. A `TapoKasaConnectionError` is raised when the socket cannot be opened or none of the datagrams could be sent; when only some could not, a debug line tells how many, with the latest error ("%s of the %s datagrams of a search could not be sent: %r"). Nothing is identified nor logged in to there. See [Camera search](#camera-search) for the ports, the bounds and what is done with the answers.

The wire details are in [discovery](../protocols/discovery.md).

### Request layer

`TapoKasaProtocol(transport, dialect, *, pause)` (`client/protocol.py`) turns method calls into requests for one connection, shared by the root device and its children.

**Priority gate.** Every logical query, attempts and pauses included, holds the connection's `TapoKasaGate` from its first request to its last, so that the queries of a hub and of the children it relays for never interleave. Waiting queries are served by `TapoKasaPriority`: `WRITE` (writes, and the reads asked for at once: `async_read_now` and those of a pairing search), then `EVENT` (trigger logs), then `STATE` (the state poll, the child lists and the reads on demand), then `SLOW` (reads with an interval, and the state read of a camera behind a hub). Inside a class they are served in order of arrival, except the slow reads that name their device (`owner`): those take turns, the device whose latest turn is the oldest first, and a slow read that waits longer than `SLOW_READ_TIMEOUT` is dropped without traffic (`TapoKasaDroppedError`), its device coming first at its next refresh. A query that holds the gate keeps it to its end; its own time limit bounds how long.

| Operation | Use |
| --- | --- |
| `async_query(requests, *, child_id=None, child_dialect=None, retries=DEFAULT_RETRIES, priority=STATE, timeout=None, write=None, owner=None)` | Several methods; returns one outcome per request, in order: the result object, or the `TapoKasaDeviceError` the device answered for that method. Used by refreshes and the negotiation. A query of `WRITE` priority is a write unless `write=False`. |
| `async_call(method, params, ...)` | One method; raises the error it reports. Used by every write that is not a native request, by the reads on demand and by the reads asked for at once. |
| `async_native(verb, payload, ...)` | Camera-dialect `get`/`set`/`do` request (`{"method": verb, **payload}`); a `get` whose answer lacks or empties a requested module is an error (`CODE_NOT_QUERIED`). |
| `async_list(method, params, key, child_id=None, *, child_dialect, priority)` | Paged list, returned as a `TapoKasaChildList` that tells whether it was read in full. |
| `async_query_children(requests, *, priority, retries, timeout)` | One method relayed to each of several children, in one batch of the parent when it takes it. Used by the trigger log poller and the slow reads of sub-GHz children. |
| `identify_by(request, check)`, `vouch()` | The read that tells the device of the connection apart, sent before a query of `WRITE` priority on a session not vouched for, with the check that raises for the answer of another device, both handed over by the device layer (`async_connect`); the taking of the open session for the device's own, once the device was just read on it: the parameters its login proved (`proven`) become those the device is known by, never those another device proved in its place. |
| `gate`, `children_batching`, `forget(child_id)`, `reset()`, `async_close()` | The gate; whether relays to several children still share a batch; forget what was learned of a child that left; forget the session; close, once every query under way or waiting has ended, so that the connection a reload opens at once never meets the previous one on the wire. A query that comes later raises `TapoKasaDroppedError` without traffic ("Query dropped, its connection being closed", debug). |

Dialect differences live in one `_Rules` table (`_RULES`):

| Rule | Camera dialect | Smart dialect |
| --- | --- | --- |
| `batch_size` | unlimited | 5 |
| `batch_single` (one method still in a batch) | yes | no |
| `batch_fallback` (batches given up for a while for a device that cannot take them) | no | yes |
| `bare_success` (a device reached directly may leave the code out of a successful answer, as the H200 does) | yes | no |
| `relay_method`, `relay_params`, `relay_member` | `controlChild` with `childControl: {device_id, request_data}`, answer in `response_data` | `control_child` with `{device_id, requestData}`, answer in `responseData` |
| `relay_batched` (one relay still travels in a batch of the parent) | yes | no |
| `relay_stamped` (relay carries `request_time_milis` and `terminal_uuid`) | no | yes |
| `relay_spread` (children dialects that get one relay per method, all in one batch of the parent) | smart children (sub-GHz devices of a camera hub) | none |
| `relayed_codes` (the child answers with the codes of relayed answers) | no | yes |
| `relay_unbatched` (codes by which the parent refuses to relay a batch to a child) | `40210`, `-40210` | none |
| `page` | `start_index` inside the first module of the params | `start_index` at the top of the params |

**Batches** (`_batches`) never contain the same method twice, so answers are paired with requests by method name, whatever order the device answers in; methods in `_UNBATCHED` (`connectAp`, `getConnectStatus`, `scanApList`) always travel alone; a method a batch leaves unanswered is sent again alone, unless it is a write the device took the batch of. A batch the device failed to run as a whole (`_CODE_BATCH_FAILED` 1200 at the top) has its methods sent alone, without giving batches up. A smart device that proves unable to take batches (`_NO_BATCH_CODES` -1003 at the top of a batch, or a batch left without an answer in time) is asked method by method (`_Fallback`) until `_REARM_SUCCESSES` (10) queries succeeded that way or `_REARM_DELAY` (3600 s) passed; each new refusal in a row stretches both, up to `_MAX_REARM_FACTOR` (24). Once due, batches are tried again, but only a batch the device takes puts them back in use (`worked`, logged as "%s taken by the device again"); a batch that fails as a whole for another reason changes nothing. A child that does not understand a batch relayed to it (a code of `_INNER_REFUSAL_CODES`, or a smart child that answers without any code or of which the parent brings nothing back), or whose camera hub refuses to relay it (`relay_unbatched`), gets its methods one by one for a while too. A give-up caused by a code, of the device, of the child or of the parent (`-1003`, `relay_unbatched`, a coded refusal of the child, a shared batch refused by a code), is kept whatever becomes of the query; any other give-up is taken back when the query fails, is cancelled or runs out of time (`_give_up`, `_async_hold`), and a failed query never puts batches back in use.

**Relays.** A child of the parent's dialect gets its methods in one relay, batched the way of that dialect; a smart child of a camera hub gets one relay per method, all in one batch of the hub (`relay_spread`). Relays to several children can share one batch of the parent (`async_query_children`); a parent that refuses such a batch gets one request per child for a while (`children_batching`), counted like the batch fallback. Answers of the relays of one batch are paired by position only when one answer comes for each relay and none names another device or read (`_IDENTITY_METHOD` `get_device_info` is the only read whose answer names its device); otherwise each relay is sent again alone. A failure the parent reports for the relay itself (a child it cannot reach, a model it does not relay to) becomes the error of every method of that relay and never puts the parent session in question; neither does a relay that runs out of time. Codes inside relayed answers are classified by `refusal(..., relayed=True)`; `err_code` (`_KEY_ERR_CODE`) is read where `error_code` is missing.

**Failures and attempts** (`_async_run`). A method the device refuses is an outcome; the query as a whole fails when the device cannot be reached, its answer cannot be used, or the code at the top of an answer means a lost session (`RETRYABLE_CODES` at the top of a batch, only `SESSION_CODES` at the top of a single method, so that a method the device lacks never costs a session), refused credentials (`AUTH_CODES` → `TapoKasaAuthError`), suspended logins (`LOCKOUT_CODES` → `TapoKasaLockoutError`, except at the top of a relay or of a batch of relays, where the code is the parent's verdict on the relays and stays the refusal of their methods) or a repeated request (`RATE_CODES`). A refusal of the credentials and a suspension are handed to the transport (`note_refusal`) before the query fails with the error it returns, so that no login follows them on the connection and a lockout always tells its seconds. A code at the top of an answer that can only mean a lost session (`SESSION_CODES`) raises `TapoKasaSessionLostError`: the device answered it in place of the request, which it did not run. The attempts (`_async_attempts`) follow the failure:

| Failure | Read | Write |
| --- | --- | --- |
| `TapoKasaRateError` (`RATE_CODES`) | Sent again once on the same session after `RETRY_PAUSE`: the device ran nothing. | The same. |
| `TapoKasaRefusedError` (connection refused) | Opened again after 1, 2 then 4 seconds (`_REFUSED_PAUSES`), once a query of the connection succeeded (`_answered`) and while the pause ends before the deadline of the query; these attempts count apart from the retries, and the refusal is raised once they are used up. Logged at debug level as "Connection refused by the device, opened again in %s s". | The same: nothing was sent. |
| `TapoKasaSessionLostError`, `TapoKasaCrossedLoginError` included | Sent again on a new session after `RETRY_PAUSE`, within `retries`. | Sent again once on a new session after `RETRY_PAUSE`: the device did not run it. |
| Other `TapoKasaRetryableError`, `TapoKasaTimeoutError` | Sent again on a new session after `RETRY_PAUSE`, within `retries`; a relayed read that ran out of time is not, its parent keeping its session. | Not sent again: the device may have run it. |
| `TapoKasaOtherDeviceError` (another device at the address, met by the identity read below) | Raised at once, on the session as it is: that device would answer the next attempt as well. | The same. |
| Other `TapoKasaConnectionError` (broken connection, server error of a busy device) | Sent again on the same session after `CONNECTION_PAUSE`, within `retries`. | Not sent again. |
| Anything else | The query fails on a forgotten session. | The same. |

**Urgent queries and the identity of the device** (`_async_vouch`). The network may give the address of the device to another one of the same account, which takes the login. A write would then change that device, and the answer to a read asked for at once (`async_read_now`) would be kept as the state of the expected one, since no identity read travels with it as at a refresh. Each attempt of a query of `WRITE` priority, write or read, therefore starts with the identity read of `identify_by` unless the session it goes out on is known to be the device's own, that is the very session `vouch()` was last called on: before the first such query of a connection whose session was lost or expired, and on each session opened to send one again. Another device raises `TapoKasaOtherDeviceError`, receives nothing of the query and is not asked again; the device itself vouches for the session, on which the next queries need no such read.

`retries` is `DEFAULT_RETRIES` (1) for a read and 0 for a write; a session opened again that way is not opened again before a query succeeds (`_renewable`). Each attempt left is logged at debug level as "Query not completed by the device, %s attempts left". A write the device may have run is never sent again.

**Lists** (`async_list`): pages are asked with `start_index` until the announced `sum` is reached. A page that fails after the first, comes empty or short before the total, announces another total, starts elsewhere, lacks its list, repeats or omits a device identifier, or reaching `_MAX_PAGES` (50), leaves the list incomplete (`complete=False`) instead of failing the query. A page that takes the list or its total beyond `MAX_CHILDREN`, or its compact JSON size beyond `_MAX_LIST_SIZE` (4 KiB per child), is left out and ends the list. A list without `sum` is complete once a page comes empty or shorter than the previous one. The entries of each page are gathered by `collect_entries` (`client/models.py`), and the list is returned by the module function `answered_list(method, entries, *, complete)`, which logs a list left incomplete at debug level ("List of %s left incomplete by the device", logger `custom_components.tapo_kasa.client.protocol`); the list of the cameras a camera hub lists apart goes through the same two helpers (`general_list`, `_async_general_list`). See [requests](../protocols/requests.md).

### Query catalogue

`client/catalog.py` declares, once, every read the client sends during a negotiation or a refresh, as a module-level `TapoKasaQuery` constant. The rest of the integration refers to reads by these constants, never by method name; the result of a read is stored in the snapshot under `query.key`. Reads of the smart dialect are named `SMART_*`; the `CHIME_*` names are kept for reads that only a chime is sent, or that a chime is sent at another pace than a hub (`CHIME_PAIRS`, `CHIME_TIME`, `CHIME_FW_DOWNLOAD`, `CHIME_ALARMS`).

A query declares:

| Field | Meaning |
| --- | --- |
| `key` | Unique name; the key of the result in `TapoKasaSnapshot.values`. Several queries share a wire method and differ by their parameters or their pace (`getAlertConfig` twice, `getLastAlarmInfo` twice, `getSirenStatus` and `getSirenTypeList` for camera and hub, `get_device_time` and `get_fw_download_state` for hub and chime, `get_device_info` for a hub and for a valve), so the key, not the method, identifies a read. |
| `method`, `params` | The wire method and its parameters. In the camera dialect the parameters select what is answered far more than the method name (for example `getLdc` with `{"image": {"name": ["switch", "common"]}}`). |
| `component`, `alternatives` | Component the device must have negotiated (from `getAppComponentList`, `component_nego`, or the hub's child component list for a child), or any one of the alternatives. Set only where the component predicts the answer exactly; `None` sends the read anyway. |
| `ungated` | Kinds sent the read whatever they negotiated, because they answer it without listing a component (the chime for `SMART_ALARM_TYPES` and `SMART_LATEST_FW`). |
| `kinds` | Kinds of device the read applies to; `None` for all. |
| `children` / `root` | Whether the read is sent to hub children and to devices reached directly. |
| `interval` | Seconds between two reads on one device; `None` reads it at every refresh. A read that is not due keeps its last result. |

`_applies(query, info)` in `client/device.py` combines the conditions when a `TapoKasaDevice` is built: `(query.children if info.parent_id else query.root) and (kinds is None or info.kind in kinds) and query.negotiated(info)`. A read that passes but that the device keeps refusing is held back and finally given up by the device layer (see [Refresh](#refresh-plan-backoff-and-normalisation)), so an ungated read costs at most a few refusals.

Every read of the catalogue, from the constants of `client/catalog.py` ("Sent to" combines `root` and `children`; "When" is the `interval`, or the moment of a read kept out of the refresh). `UNREFRESHED_QUERIES` maps each read kept out of the refresh to a `TapoKasaReadMoment`, the one place that tells when it is sent: `COMPONENTS` and `SMART_COMPONENTS` at `CONNECTION`, the negotiation of `async_connect` at the setup of the entry and at each reload, never during refreshes, not even after the device reports a new firmware; `CHILD_CATEGORIES` and `SMART_CHILD_CATEGORIES` at `PAIRING`, when a pairing scan starts; `CHILD_ENTRY` at `NEVER`: it holds, in the snapshot of a sub-GHz child, the entry the hub lists it with, taken from each child list of the hub. The child lists and the component lists of the children (`CHILD_DEVICES`, `CHILD_COMPONENTS`, `SMART_CHILD_DEVICES`, `SMART_CHILD_COMPONENTS`, `_CHILD_LISTS` in `client/device.py`) are read in pages by `async_read_children`, in queries of their own, and the list of the cameras a camera hub lists apart (`GENERAL_CAMERAS`, which joins them in `_LISTS`) in a single slow read of its own; none of them is ever sent in the query of a refresh.

| Constant | Key | Method | Params | Component | Kinds | Sent to | When |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `DEVICE_INFO` | `device_info` | `getDeviceInfo` | `{"device_info":{"name":["basic_info"]}}` | none | all | root and children | every refresh |
| `COMPONENTS` | `components` | `getAppComponentList` | `{"app_component":{"name":"app_component_list"}}` | none | all | root only, in the negotiation (a child gets its components from the child component list of its hub) | at connection |
| `LENSES` | `lenses` | `getAllChnInfo` | `{"system":{"table":"chn_info"}}` | none | camera, doorbell | root and children | every refresh |
| `CONNECTION` | `connection` | `getConnectionType` | `{"network":{"get_connection_type":[]}}` | none | all | root only | every refresh |
| `IP_ADDRESS` | `ip_address` | `getDeviceIpAddress` | `{"network":{"name":["wan"]}}` | none | all | root only | every refresh |
| `TIMEZONE` | `timezone` | `getTimezone` | `{"system":{"name":["basic"]}}` | none | all | root and children | every refresh |
| `CLOCK` | `clock` | `getClockStatus` | `{"system":{"name":"clock_status"}}` | none | all | root and children | every refresh |
| `DST` | `dst` | `getDstRule` | `{"system":{"name":"dst"}}` | none | all | root only | every refresh |
| `DIAGNOSE_MODE` | `diagnose_mode` | `getDiagnoseMode` | `{"system":{"name":"sys"}}` | none | all | root only | every refresh |
| `FIRMWARE_STATUS` | `firmware_status` | `getFirmwareUpdateStatus` | `{"cloud_config":{"name":"upgrade_status"}}` | none | all | root and children | every refresh |
| `FIRMWARE_LATEST` | `firmware_latest` | `getCloudConfig` | `{"cloud_config":{"name":["upgrade_info"]}}` | none | all | root and children | every refresh |
| `AUTO_UPGRADE` | `auto_upgrade` | `getFirmwareAutoUpgradeConfig` | `{"auto_upgrade":{"name":["common"]}}` | none | all | root only | every refresh |
| `REBOOT_SCHEDULE` | `reboot_schedule` | `getReboot` | `{"timing_reboot":{"name":["reboot"]}}` | none | all | root only | every refresh |
| `LED` | `led` | `getLedStatus` | `{"led":{"name":["config"]}}` | led | all | root and children | every refresh |
| `STORAGE` | `storage` | `getSdCardStatus` | `{"harddisk_manage":{"table":["hd_info"]}}` | none | all | root and children | every refresh |
| `LENS_MASK` | `lens_mask` | `getLensMaskConfig` | `{"lens_mask":{"name":["lens_mask_info"]}}` | lensMask | camera, doorbell | root and children | every refresh |
| `PRIVACY_ZONES` | `privacy_zones` | `getCoverConfig` | `{"cover":{"name":["cover"]}}` | none | camera, doorbell | root and children | every refresh |
| `NOTIFICATIONS` | `notifications` | `getMsgPushConfig` | `{"msg_push":{"name":["chn1_msg_push_info"]}}` | none | camera, doorbell | root and children | every refresh |
| `MOTION_DETECTION` | `motion_detection` | `getDetectionConfig` | `{"motion_detection":{"name":["motion_det"]}}` | detection | camera, doorbell | root and children | every refresh |
| `PERSON_DETECTION` | `person_detection` | `getPersonDetectionConfig` | `{"people_detection":{"name":["detection"]}}` | personDetection | camera, doorbell | root and children | every refresh |
| `VEHICLE_DETECTION` | `vehicle_detection` | `getVehicleDetectionConfig` | `{"vehicle_detection":{"name":["detection"]}}` | vehicleDetection | camera, doorbell | root and children | every refresh |
| `PET_DETECTION` | `pet_detection` | `getPetDetectionConfig` | `{"pet_detection":{"name":["detection"]}}` | petDetection | camera, doorbell | root and children | every refresh |
| `BABY_CRY_DETECTION` | `baby_cry_detection` | `getBCDConfig` | `{"sound_detection":{"name":["bcd"]}}` | babyCryDetection | camera, doorbell | root and children | every refresh |
| `BARK_DETECTION` | `bark_detection` | `getBarkDetectionConfig` | `{"bark_detection":{"name":["detection"]}}` | barkDetection | camera, doorbell | root and children | every refresh |
| `MEOW_DETECTION` | `meow_detection` | `getMeowDetectionConfig` | `{"meow_detection":{"name":["detection"]}}` | meowDetection | camera, doorbell | root and children | every refresh |
| `GLASS_DETECTION` | `glass_detection` | `getGlassDetectionConfig` | `{"glass_detection":{"name":["detection"]}}` | glassDetection | camera, doorbell | root and children | every refresh |
| `TAMPER_DETECTION` | `tamper_detection` | `getTamperDetectionConfig` | `{"tamper_detection":{"name":["tamper_det"]}}` | none | camera, doorbell | root and children | every refresh |
| `LINE_CROSSING_DETECTION` | `line_crossing_detection` | `getLinecrossingDetectionConfig` | `{"linecrossing_detection":{"name":["detection","arming_schedule"]}}` | linecrossingDetection | camera, doorbell | root and children | every refresh |
| `IMAGE` | `image` | `getLdc` | `{"image":{"name":["switch","common"]}}` | none | camera, doorbell | root and children | every refresh |
| `LIGHT_FREQUENCY` | `light_frequency` | `getLightFrequencyInfo` | `{"image":{"name":["common"]}}` | none | camera, doorbell | root and children | every refresh |
| `ROTATION` | `rotation` | `getRotationStatus` | `{"image":{"name":["switch"]}}` | none | camera, doorbell | root and children | every refresh |
| `NIGHT_VISION` | `night_vision` | `getNightVisionModeConfig` | `{"image":{"name":["switch"]}}` | none | camera, doorbell | root and children | every refresh |
| `NIGHT_VISION_CAPABILITY` | `night_vision_capability` | `getNightVisionCapability` | `{"image_capability":{"name":["supplement_lamp"]}}` | none | camera, doorbell | root and children | every refresh |
| `WHITE_LAMP_STATUS` | `white_lamp_status` | `getWhitelampStatus` | `{"image":{"get_wtl_status":["null"]}}` | none | camera, doorbell | root and children | every refresh |
| `WHITE_LAMP_CONFIG` | `white_lamp_config` | `getWhitelampConfig` | `{"image":{"name":["switch"]}}` | none | camera, doorbell | root and children | every refresh |
| `WHITE_LAMP_CAPABILITY` | `white_lamp_capability` | `getWhitelampCapability` | `{"image_capability":{"name":"white_lamp"}}` | none | camera, doorbell | root and children | every refresh |
| `FLOODLIGHT_STATUS` | `floodlight_status` | `getFloodlightStatus` | `{"floodlight":{"get_floodlight_status":""}}` | none | camera, doorbell | root and children | every refresh |
| `FLOODLIGHT_CONFIG` | `floodlight_config` | `getFloodlightConfig` | `{"floodlight":{"name":"config"}}` | none | camera, doorbell | root and children | every refresh |
| `FLOODLIGHT_CAPABILITY` | `floodlight_capability` | `getFloodlightCapability` | `{"floodlight":{"name":"capability"}}` | none | camera, doorbell | root and children | every refresh |
| `NIGHT_LIGHT` | `night_light` | `getNightlightStatus` | `{"nightlight":{"get_nightlight_status":0}}` | none | camera, doorbell | root and children | every refresh |
| `ALARM_CONFIG` | `alarm_config` | `getAlarmConfig` | `{"msg_alarm":{}}` | none | camera, doorbell | root and children | every refresh |
| `ALERT_CONFIG` | `alert_config` | `getAlertConfig` | `{"msg_alarm":{"name":["chn1_msg_alarm_info","capability"],"table":["usr_def_audio"]}}` | none | camera, doorbell | root only | every refresh |
| `ALERT_CONFIG_BASIC` | `alert_config_basic` | `getAlertConfig` | `{"msg_alarm":{"name":["chn1_msg_alarm_info"],"table":["usr_def_audio"]}}` | none | camera, doorbell | root only | every refresh |
| `ALARM_INFO` | `alarm_info` | `getLastAlarmInfo` | `{"msg_alarm":{"name":["chn1_msg_alarm_info"]}}` | none | camera, doorbell | root only | every refresh |
| `LAST_ALARM` | `last_alarm` | `getLastAlarmInfo` | `{"system":{"name":["last_alarm_info"]}}` | detection | camera, doorbell | root and children | every refresh |
| `ALERT_TYPES` | `alert_types` | `getAlertTypeList` | `{"msg_alarm":{"name":"alert_type"}}` | none | camera, doorbell | root and children | every refresh |
| `ALERT_EVENT_TYPES` | `alert_event_types` | `getAlertEventType` | `{"msg_alarm":{"table":"msg_alarm_type"}}` | none | camera, doorbell | root and children | every refresh |
| `SIREN_STATUS` | `siren_status` | `getSirenStatus` | `{"msg_alarm":{}}` | none | camera, doorbell | root and children | every refresh |
| `SIREN_TYPES` | `siren_types` | `getSirenTypeList` | `{"msg_alarm":{}}` | none | camera, doorbell | root and children | every refresh |
| `HUB_SIREN_STATUS` | `hub_siren_status` | `getSirenStatus` | `{"siren":{}}` | siren | hub | root and children | every refresh |
| `HUB_SIREN_CONFIG` | `hub_siren_config` | `getSirenConfig` | `{"siren":{}}` | siren | hub | root and children | every refresh |
| `HUB_SIREN_TYPES` | `hub_siren_types` | `getSirenTypeList` | `{"siren":{}}` | siren | hub | root and children | every refresh |
| `AUDIO` | `audio` | `getAudioConfig` | `{"audio_config":{"name":["speaker","microphone","record_audio"]}}` | none | camera, doorbell | root and children | every refresh |
| `VIDEO_QUALITIES` | `video_qualities` | `getVideoQualities` | `{"video":{"name":["main"]}}` | none | camera, doorbell | root and children | every refresh |
| `VIDEO_CAPABILITY` | `video_capability` | `getVideoCapability` | `{"video_capability":{"name":["main","minor"]}}` | none | camera, doorbell | root and children | every refresh |
| `RECORD_PLAN` | `record_plan` | `getRecordPlan` | `{"record_plan":{"name":["chn1_channel"]}}` | none | camera, doorbell | root and children | every refresh |
| `PRESETS` | `presets` | `getPresetConfig` | `{"preset":{"name":["preset"]}}` | ptz | camera, doorbell | root and children | every refresh |
| `TARGET_TRACK` | `target_track` | `getTargetTrackConfig` | `{"target_track":{"name":["target_track_info"]}}` | targetTrack | camera, doorbell | root and children | every refresh |
| `SMART_TRACK` | `smart_track` | `getSmartTrackConfig` | `{"smart_track":{"name":"smart_track_info"}}` | none | camera, doorbell | root and children | every refresh |
| `PATROL` | `patrol` | `getPatrolAction` | `{"patrol":{"get_patrol_action":{}}}` | none | camera, doorbell | root and children | every refresh |
| `MUSIC_CONFIG` | `music_config` | `getMusicConfig` | `{"music":{"get_music_config":0}}` | none | camera, doorbell | root and children | every refresh |
| `MUSIC_LIST` | `music_list` | `getMusicList` | `{"music":{"get_music_list":0}}` | none | camera, doorbell | root and children | every refresh |
| `QUICK_RESPONSES` | `quick_responses` | `getQuickRespList` | `{"quick_response":{"table":["quick_resp_audio"]}}`, then `{"quick_response":{}}` (`fallback_params`) when the device refuses the table or answers it with nothing | none | camera, doorbell | root and children | every refresh |
| `LENS_LINKAGE` | `lens_linkage` | `getDualCamLinkage` | `{"dual_cam_linkage":{"name":"linkage_state"}}` | none | camera, doorbell | root and children | every refresh |
| `LINKAGE_TARGETS` | `linkage_targets` | `readLinkageTargetSetting` | `{"dual_cam_linkage":{"read_linkage_target_setting":{}}}` | none | camera, doorbell | root and children | every refresh |
| `LINKAGE_CAPABILITY` | `linkage_capability` | `getLinkageTargetCapability` | `{"dual_cam_linkage":{"name":"linkage_target_capability"}}` | none | camera, doorbell | root and children | every refresh |
| `CHILD_DEVICES` | `child_devices` | `getChildDeviceList` | `{"childControl":{"start_index":0}}` | childControl | hub | root only | every refresh of the hub, in pages, in a query of its own |
| `CHILD_COMPONENTS` | `child_components` | `getChildDeviceComponentList` | `{"childControl":{"start_index":0}}` | childControl | hub | root only | after a child list, when a listed child is new, has no components known (held back longer after each read that leaves it out) or reports a new firmware |
| `CHILD_CATEGORIES` | `child_categories` | `getSupportChildDeviceCategory` | `{"childControl":{}}` | childQuickSetup | hub | root only | when a pairing scan starts |
| `GENERAL_CAMERAS` | `general_cameras` | `getGeneralDeviceList` | `{"general_camera_manage":{"paired_general_device_list":{}}}` | generalCameraManage | hub | root only | every refresh of the hub, after the child list and before the child components, as a slow read (`SLOW_READ_TIMEOUT`); held back after a failure as a refused read (`_hold`), an answer `general_list` cannot use and a lost session at the top of its batch included; not sent again, without a hold, once the hub refused it as a method or parameters it does not have, in the answer of the method or at the top of its batch, at any read before it answered the list (`general_refused`); asked again at once by a new connection or by a refresh whose read of the identity of the hub reports another firmware, the components of a hub being read at the connection alone |
| `GENERAL_ENTRY` | `general_entry` | `getGeneralDeviceList` | `none` | none | camera, doorbell | children only | never sent: filled from each list of the cameras the hub lists apart, for those cameras only |
| `SMART_INFO` | `smart_info` | `get_device_info` | `none` | none | chime, hub | root only | every refresh |
| `SMART_COMPONENTS` | `smart_components` | `component_nego` | `none` | none | all | root only, in the negotiation | at connection |
| `SMART_CHILD_DEVICES` | `smart_child_devices` | `get_child_device_list` | `{"start_index":0}` | none | hub | root only | every refresh of the hub, in pages, in a query of its own |
| `SMART_CHILD_COMPONENTS` | `smart_child_components` | `get_child_device_component_list` | `{"start_index":0}` | none | hub | root only | after a child list, when a listed child is new, has no components known (held back longer after each read that leaves it out) or reports a new firmware |
| `CHILD_ENTRY` | `child_entry` | `get_child_device_list` | `none` | none | accessory, button, climate_sensor, contact_sensor, leak_sensor, motion_sensor, switch, thermostat | children only | never sent: filled from each child list of the hub |
| `SMART_CHILD_CATEGORIES` | `smart_child_categories` | `get_support_child_device_category` | `none` | child_quick_setup | hub | root only | when a pairing scan starts |
| `CHIME_PAIRS` | `chime_pairs` | `get_pair_list` | `none` | none | chime | root and children | every refresh |
| `SMART_ALARM_CONFIG` | `smart_alarm_config` | `get_alarm_configure` | `none` | alarm | hub | root only | 3600 s |
| `SMART_ALARM_TYPES` | `smart_alarm_types` | `get_support_alarm_type_list` | `none` | alarm; ungated for chime | chime, hub | root only | 86400 s |
| `SMART_LED` | `smart_led` | `get_led_info` | `none` | led | hub | root only | 3600 s |
| `SMART_CLOUD` | `smart_cloud` | `get_connect_cloud_state` | `none` | cloud_connect | accessory, button, chime, climate_sensor, contact_sensor, hub, leak_sensor, motion_sensor, switch, thermostat | root and children | 3600 s |
| `SMART_TIME` | `smart_time` | `get_device_time` | `none` | none | hub | root only | 3600 s |
| `CHIME_TIME` | `chime_time` | `get_device_time` | `none` | none | chime | root only | every refresh |
| `SMART_LATEST_FW` | `smart_latest_fw` | `get_latest_fw` | `none` | firmware; ungated for chime | accessory, button, chime, climate_sensor, contact_sensor, hub, leak_sensor, motion_sensor, switch, thermostat | root and children | 86400 s |
| `SMART_FW_DOWNLOAD` | `smart_fw_download` | `get_fw_download_state` | `none` | firmware | accessory, button, climate_sensor, contact_sensor, hub, leak_sensor, motion_sensor, switch, thermostat | root and children | 3600 s |
| `CHIME_FW_DOWNLOAD` | `chime_fw_download` | `get_fw_download_state` | `none` | none | chime | root only | every refresh |
| `SMART_AUTO_UPDATE` | `smart_auto_update` | `get_auto_update_info` | `none` | firmware | chime, hub | root only | 3600 s |
| `SMART_DEVICE_LOAD` | `smart_device_load` | `get_device_load_info` | `none` | device_load | hub | root only | 3600 s |
| `SMART_DOUBLE_CLICK` | `smart_double_click` | `get_double_click_info` | `none` | double_click | button | children only | 3600 s |
| `SMART_USAGE` | `smart_usage` | `get_device_usage` | `none` | none | switch | children only | 600 s |
| `SMART_CHILD_INFO` | `smart_child_info` | `get_device_info` | `none` | boost_mode (or holdon_mode, smart_control_schedule) | thermostat | children only | 600 s |
| `SMART_TEMP_CORRECTION` | `smart_temp_correction` | `get_temperature_correction` | `none` | temperature_correction | thermostat | children only | 86400 s |
| `CHIME_ALARMS` | `chime_alarms` | `get_chime_alarm_configure` | `none` | none | chime | root and children | every refresh |

The tuples and sets that group them:

| Symbol | Content |
| --- | --- |
| `CAMERA_QUERIES` | Every camera-dialect read above except `COMPONENTS` and `CHILD_CATEGORIES`, in the order listed: the refresh vocabulary of the camera dialect. |
| `SMART_QUERIES` | `SMART_INFO`, `SMART_CHILD_DEVICES`, `SMART_CHILD_COMPONENTS`, `CHIME_PAIRS`, `SMART_ALARM_CONFIG`, `SMART_ALARM_TYPES`, `SMART_LED`, `SMART_CLOUD`, `SMART_TIME`, `CHIME_TIME`, `SMART_LATEST_FW`, `SMART_FW_DOWNLOAD`, `CHIME_FW_DOWNLOAD`, `SMART_AUTO_UPDATE`, `SMART_DEVICE_LOAD`, `SMART_DOUBLE_CLICK`, `SMART_USAGE`, `SMART_CHILD_INFO`, `SMART_TEMP_CORRECTION`, `CHIME_ALARMS`: the refresh vocabulary of the smart dialect. |
| `UNREFRESHED_QUERIES` | Mapping of each read kept out of the refresh to its `TapoKasaReadMoment` (`CONNECTION`, `PAIRING`, `NEVER`): `COMPONENTS` and `SMART_COMPONENTS` at connection, `CHILD_CATEGORIES` and `SMART_CHILD_CATEGORIES` at pairing, `CHILD_ENTRY` and `GENERAL_ENTRY` never. Iterating it gives the reads. |
| `INTERNAL_QUERIES` | Reads the device layer needs itself, sent whether or not an entity wants them: identity, components, lenses, child lists and categories, the cameras a hub lists apart (`GENERAL_CAMERAS`), `CHILD_ENTRY`, `GENERAL_ENTRY`, `CHIME_PAIRS` and `TIMEZONE` (in which recordings are listed). |
| `DIAGNOSTIC_QUERIES` | `DST`: kept for the diagnostics alone (it explains a clock one hour off). |
| `LENS_QUERIES` | Reads a multi-lens camera answers once per lens when the lenses are listed in the parameters: `MOTION_DETECTION`, `PERSON_DETECTION`, `VEHICLE_DETECTION`, `PET_DETECTION`, `TAMPER_DETECTION`, `LINE_CROSSING_DETECTION`, `IMAGE`, `LIGHT_FREQUENCY`, `NIGHT_VISION`, `WHITE_LAMP_CONFIG`. |

The module also holds:

| Symbol | Role |
| --- | --- |
| `ALARM_SECTION` | `("msg_alarm", "chn1_msg_alarm_info")`, path of the alarm section of current cameras. |
| `ALARM_SOURCES` | The four places of the alarm settings by precedence: `ALARM_CONFIG` (flat), `ALERT_CONFIG`, `ALERT_CONFIG_BASIC`, `ALARM_INFO` (each with the path of the settings inside it). Used by the select, number and siren platforms. |
| `MOTION_POSITION`, `PERSON_POSITION`, `VEHICLE_POSITION`, `PET_POSITION`, `TAMPER_POSITION`, `LINE_CROSSING_POSITION` | Path of the position (`enabled`) of a detection inside its read and its write. Used by the switch of the detection and by its binary sensor. |
| `MAIN_LENS` | `1`: lens whose settings stand for a multi-lens camera. |
| `LENS_SUFFIX`, `LENS_KEY` | `_chn` and `chn_id`: per-lens section suffix and lens list member. |
| `CHILD_LIST_KEY` | `child_device_list`. |
| `GENERAL_LIST_PATH` | `("general_camera_manage", "paired_general_device_list")`: path of the list of the cameras a camera hub lists apart, in the answer of `GENERAL_CAMERAS` and in the snapshot. |
| `LISTED_DEVICES` | The reads that list the devices a hub stands for, each with the path of its list in the snapshot: `CHILD_DEVICES`, `SMART_CHILD_DEVICES` (both `child_device_list`) and `GENERAL_CAMERAS` (`GENERAL_LIST_PATH`). |
| `general_list(result)` | The cameras a camera hub lists apart, as a `TapoKasaChildList`: `None` without a `general_camera_manage` object or with a list member that is no list; a section without the list member is an empty list read in full (as an H200 on 1.6.5 answers); the entries are gathered by `collect_entries`, as those of the child list, from the first `MAX_CHILDREN` elements, the elements beyond them being left unread: the first entry of a repeated `device_id` stands for it, an object whose `device_id` is no text is kept for `_child_id` to log it as malformed, and an element that is not an object is dropped; complete only when the list has at most `MAX_CHILDREN` elements and each of them is an object that names a device of its own by a text. |
| `ALARM_SETTING_SOUND`, `ALARM_SETTING_VOLUME`, `ALARM_SETTING_DURATION`, `ALARM_SETTING_RING`, `SET_CHIME_ALARM_CONFIG` | Paths of the sound, volume, duration and ring switch in the siren settings of a hub and in the ringtone settings a chime keeps for each paired doorbell (`ALARM_SETTING_RING` exists on the chime side only), and the write `set_chime_alarm_configure` of the latter. `chime_ringtone(snapshot, mac)` returns the settings of one doorbell. |
| `STOP_PATROL` | `TapoKasaRequest` `cruiseStop` with `{"motor": {"cruise_stop": {}}}`. |
| `on_off(enabled)` | `"on"` / `"off"`. |
| `nest(*path, value=)` | Builds `{"a": {"b": {"c": value}}}`, the shape of nearly every camera write. |
| `write_request(method, *path, value=)` | `TapoKasaRequest` with `nest` parameters. |
| `lens_params(module, section, values, lens)`, `section_params(...)` | Per-lens write form `{module: {"chn_id": [lens], "<section>_chn": {"<lens>": values}}}`, or the plain section without a lens. |
| `child_ids(snapshot, *, general=None)` | Identifiers of the devices a hub lists, from the latest lists read in full (`LISTED_DEVICES`): both lists by default, the cameras listed apart alone with `general=True`, the child list alone with `general=False`; `None` when the snapshot holds none of these lists (never mistaken for an empty hub). |
| `rewrite(method, *path, current, changes)` | Writes a settings object whole, with some members changed, for devices that reset the members left out: the parameters themselves (`set_led_info`, `set_auto_update_info`, `set_alarm_configure`) or the object at a path inside them (`setAlertConfig`, `setReboot`). |
| `device_settings(**values)`, `valve_settings(target=, heating=)`, `child_lock(enabled)` | `set_device_info` of a sub-GHz device (`SET_DEVICE_INFO`); target temperature and frost protection of a valve; `set_child_protection` `{"enable": ...}`, sent to a valve that refuses the child lock through `set_device_info`. |
| `alarm_volume(level)`, `play_alarm(volume=, duration=, tone=)`, `ALARM_DEFAULT_VOLUME`, `ALARM_DEFAULT_DURATION` | Siren of a smart hub: a level from 0 to 1 to `TapoKasaAlarmVolume` (0 or less, or not a number, is mute), `play_alarm` with volume and duration always sent (0 plays the sound once) and the tone only when known; `normal` and 300 s when the hub tells no settings. |
| `set_clock(timestamp, current)` | `set_device_time` with the Unix seconds, `time_diff` and `region` sent back as answered. |
| `trigger_logs(start_id, page_size)`, `trigger_page(result)` | `get_trigger_logs` request, and the bounded parsing of its answer into a `TapoKasaTriggerPage` (`None` for an unusable answer). |
| `SCAN_CATEGORIES`, `scan_categories`, `scan_start`, `scan_poll`, `scan_add`, `unpair` | Pairing of a hub in either dialect: categories a smart hub searches when it tells none (`subg.trv`, `subg.trigger`, `subg.plugswitch`), `begin_scanning_child_device` / `startScanChildDevice`, `get_scan_child_device_list` / `getScanChildDeviceList`, `add_child_device_list` / `addScanChildDeviceList`, `remove_child_device_list` / `removeChildDeviceList`. |

### Trigger log tracker

`TapoKasaTriggerTracker` (`client/triggers.py`) decides, without I/O and without a clock of its own, which entries of the trigger log of one sub-GHz device are new. A hub numbers the entries of the log of each device in increasing order, hands them newest first, and pushes nothing (the identifiers of one device may leave gaps, and those of two devices cannot be compared: see [trigger logs](../devices/hubs.md#trigger-logs-and-event-history)), so the Home Assistant layer reads the pages (`get_trigger_logs`, relayed) and hands them in with the hub's time:

- The tracker arms on its first good page: what the log holds then is history, never fired. Afterwards it fires, oldest first, the entries numbered above its mark, and raises the mark.
- A page made only of new entries may hide more further back: the tracker returns `page_back_from` (the oldest identifier read) and gathers pages until one reaches the mark, the log has nothing older, the oldest gathered entry is too old to fire, or the gathered entries reach a bound (the oldest are then dropped with a warning). Whether the hub repeats the entry a page starts from or not, only entries older than every gathered one are added. A failed read changes nothing.
- Entries are aged by the hub's clock: an entry older than the stale bound when it would fire is passed over, so that a press read after an outage does not start an automation. A caller can ask whether a page holds new entries that old before handing it in, to read the hub's time first.
- A log whose newest entry is below the mark was cleared (new pairing, hub reset): the tracker arms again. The highest mark from before is kept aside until a page brings entries above the current mark, so that a starting hub answering empty pages by mistake never makes old entries fire again.

A page asked from `start_id` starts with the entry `start_id` itself; the tracker drops the identifiers it already gathered, so that entry is never fired twice.

### Device layer

`client/device.py` turns a connection into device objects. A `TapoKasaDevice` stands for one camera, doorbell, hub or chime reached directly, or for one device paired with a hub.

#### Connection and negotiation

`async_connect(session, connection, credentials, retries=DEFAULT_RETRIES, removal_lists=_REMOVAL_LISTS)`:

1. builds the transport with `create_transport` and a `TapoKasaProtocol` for the dialect;
2. sends the negotiation of the dialect as one query (`_NEGOTIATIONS`): camera dialect `DEVICE_INFO`, `COMPONENTS`, `LENSES`; smart dialect `SMART_INFO`, `SMART_COMPONENTS`, `CHIME_PAIRS` (a smart hub refuses the chime read, which costs less than a second query). A refusal of a read in `_REQUIRED` (`DEVICE_INFO`, `COMPONENTS`, `SMART_INFO`) fails the connection; the others are optional. This is the only time the component list of a device reached directly is read (`TapoKasaReadMoment.CONNECTION`): at the setup of its entry and at each reload, never during refreshes; a new firmware of that device reloads the entry once (see the coordinator), which reads it again;
3. builds the `TapoKasaDeviceInfo` with `_info` from `device_info.basic_info` (camera dialect) or the top-level answer (smart dialect), the components with `_components` (entries `{name, version}` of the camera dialect and `{id, ver_code}` of the smart dialect, from `components.app_component.app_component_list` or `component_list`), the lenses from `_lenses`, and for a chime the paired doorbell MAC addresses (`_paired`);
4. for a hub, runs `async_read_children`: its child list, then for a camera hub with `generalCameraManage` the cameras it lists apart (`GENERAL_CAMERAS`), then the component list of its children (`_CHILD_LISTS`: `CHILD_DEVICES` / `CHILD_COMPONENTS` in the camera dialect, `SMART_CHILD_DEVICES` / `SMART_CHILD_COMPONENTS` in the smart dialect), paged with `async_list`, and builds one child `TapoKasaDevice` per entry the client drives (`_child_kind`: a camera category, `camera` or `ipcamera`, gives `camera` or `doorbell`, a `subg.*` category its sub-GHz kind), sharing the hub's protocol, with `parent_id` set to the hub's `device_id`, its `category` and its own components. An entry whose identifier is not a text matching `_CHILD_ID` (1 to 64 hexadecimal digits) is left out of any list, which `_child_id` logs once at warning level without the identifier ("Device listed by a hub left out, its identifier is malformed"), and an entry `_usable` finds malformed builds no device (see [Children of a hub](#children-of-a-hub)). A hub whose child reads come without their list connects without error and with no child.

Before step 4, the device hands its identity read and its check (`check_identity`) to the protocol (`identify_by`) and vouches for the session the negotiation went out on (`vouch`).

The first request of the negotiation opens the session, so `retries=0` presents the credentials exactly once (the config flow relies on this).

`_info` sets `battery_powered` (`_battery_powered`) when the device has a component of `_BATTERY_COMPONENTS` or reports a member of `_BATTERY_MEMBERS` (or `power` equal to `BATTERY`), unless `power` or `power_mode` contains `ALWAYS` (`_ALWAYS_ON`, as `W-ALWAYS-ON` of a hybrid doorbell kept awake on its wiring, which still reports its battery level): such a device streams and is read like a mains powered one; decodes a Base64 `nickname` (smart dialect) with `decode_text`, cuts the name, model, family and versions to `LABEL_LENGTH` (`_label`, `as_label`), reads the identifier whole, and keeps the identifier, kind, parent and category of a known device across refreshes.

#### Refresh plan, backoff and normalisation

`TapoKasaDevice.__init__` selects the refresh plan once: the vocabulary of the dialect (`_VOCABULARIES`: `CAMERA_QUERIES` with identity `DEVICE_INFO` at `device_info.basic_info`, or `SMART_QUERIES` with identity `SMART_INFO` at the top) filtered by `_applies`. A sub-GHz child has no identity read of its own: its identity and state come from the entry its hub lists, published as `CHILD_ENTRY`.

| Kind | Reads sent (before backoff and interval) |
| --- | --- |
| `camera`, `doorbell` reached directly | Every `CAMERA_QUERIES` read that applies to lensed devices or to all kinds, minus those gated by a component the device lacks. |
| `camera`, `doorbell` paired with a camera hub | The same, minus the reads with `children=False` (`CONNECTION`, `IP_ADDRESS`, `DST`, `DIAGNOSE_MODE`, `AUTO_UPGRADE`, `REBOOT_SCHEDULE`, `ALERT_CONFIG`, `ALERT_CONFIG_BASIC`, `ALARM_INFO`...). Sent in the class of slow reads, through the hub, within the time limit of any read (the hub may have to wake the camera). |
| camera hub | The all-kinds camera reads, the hub siren reads when the `siren` component is present, the child lists when `childControl` is present, and the cameras listed apart (`GENERAL_CAMERAS`) when `generalCameraManage` is present. |
| smart hub | `SMART_INFO`, the child lists, and on their intervals `SMART_ALARM_CONFIG`, `SMART_ALARM_TYPES`, `SMART_LED`, `SMART_CLOUD`, `SMART_TIME`, `SMART_LATEST_FW`, `SMART_FW_DOWNLOAD`, `SMART_AUTO_UPDATE`, `SMART_DEVICE_LOAD`, each gated by its component. |
| `chime` | `SMART_INFO`, `CHIME_PAIRS`, `CHIME_TIME`, `CHIME_FW_DOWNLOAD` and `CHIME_ALARMS` (once per paired doorbell) at every refresh; `SMART_ALARM_TYPES`, `SMART_LATEST_FW`, `SMART_CLOUD`, `SMART_AUTO_UPDATE` on their intervals. |
| sub-GHz child | Only the few reads it answers itself, on their intervals and never at its first refresh: `SMART_CLOUD`, `SMART_LATEST_FW`, `SMART_FW_DOWNLOAD`, and per kind `SMART_DOUBLE_CLICK` (button), `SMART_USAGE` (switch), `SMART_CHILD_INFO` and `SMART_TEMP_CORRECTION` (thermostat). |
| camera or doorbell a hub lists apart (`general`) | None: its refresh returns its snapshot, the entry the hub lists it with published as `GENERAL_ENTRY`. |

`async_refresh(wanted=None, *, wait=False)`:

- **Two classes of reads.** Reads without an interval go at every refresh in one query of `STATE` priority whose identity read is required: its refusal, like any failure of the query as a whole, fails the refresh. Reads with an interval are only due once it has passed since their last answer; they travel in a query of their own of `SLOW` priority after every other waiting query, under `SLOW_READ_TIMEOUT` on the connection of a hub, and are left for a later refresh while another slow read holds the connection or waits for it (`TapoKasaDroppedError`). A failure of that query only counts against its reads. A read in `_CLOUD_READS` (`SMART_LATEST_FW`, which waits for the vendor cloud) travels alone after the other slow reads. During `_INSTALL_WINDOW` (1800 s) after a firmware installation request, the download state is read at every refresh.
- **Wanted reads.** A caller can name the reads it wants (`wanted`): a read nobody wants is no longer sent once it answered, unless it is in `INTERNAL_QUERIES`. `wait=True` makes a camera behind a hub read its state at once instead of leaving it to the next refresh (used to tell which doorbell rang). `async_read_now(query)` reads one query ahead of the others, at `WRITE` priority as a read, and keeps the answer as one of a refresh; an error leaves the state kept as it was. On a session not vouched for, it reads the identity first: another device raises `TapoKasaOtherDeviceError` and is not asked the read.
- **Parameters** (`_variants`): `CHIME_ALARMS` takes `{"mac": <mac>}` once per paired doorbell (none without a doorbell); a `LENS_QUERIES` read on a camera with two or more lenses gets `"chn_id": [<all lenses>]` added to each module of its parameters.
- **Normalisation** (`_normalise`): drops every member whose name starts with `.`, and collapses a per-lens section `<name>_chn: {"1": {...}, "2": {...}}` to `<name>: {...}` of lens `MAIN_LENS` (or the only lens answered). Each `CHIME_ALARMS` answer is filed under the MAC address it belongs to (`_alarm_owner`), so `values["chime_alarms"]` maps MAC address → settings.
- **Backoff** (`_hold`): a refused read keeps its previous result and is held back `_BACKOFF` × failures (30 s, 60 s...); after `_MAX_FAILURES` (10) refusals in a row it is given up: its result leaves the snapshot, and it is tried again after `_GIVEN_UP_HOLD` (3600 s), doubled at each further refusal up to `_MAX_HOLD` (86400 s), wanted or not. A new firmware version or a new component list starts every read over. `backoff` exposes the holds (`TapoKasaBackoff`) for the diagnostics.
- **Sub-GHz children.** Their reads still go while the hub lists them out of reach (the hub may answer for them) but wait while the hub does not answer its own state poll. A query the hub leaves unanswered (`_UNANSWERED`: lost connection, unusable answer, lost session) counts against none of its reads.
- **Same device** (`check_identity`). The identity a device reached directly answers must hold its identifier or its MAC address (`_is_of`; one that tells neither is taken as it is): any other one raises `TapoKasaOtherDeviceError` and changes nothing, since the network may give the address to another device of the same account while the client runs. The check runs at every refresh, which then vouches for the session, and before a write or a read asked for at once on any session not vouched for (see [Request layer](#request-layer)). A child is never checked: the identity of its hub vouches for the connection they share.
- **Connection** (`connection`): the parameters the device is known by, read from the transport and so shared by the children of a hub, with the highest login version a login of the device proved. The setup of an entry stores them.
- **Result**: `TapoKasaSnapshot(info, values)` with the identity rebuilt from the answer; a refused read other than the identity is simply absent.
- **What the Home Assistant layer reads besides**: `listed_mac`, the MAC address of the list entry of a child, which only changes with that entry; `unanswered`, the reads that may still bring their first values; `start_over()`, which forgets every answer, refusal and hold of a child whose own entry read it until then, so that nothing old rings or shows. `read_soon(query)` makes a read due at the next refresh whatever its interval, unless it is held back: the base entity calls it when an object read right before a write comes without the setting, so that one odd answer does not last until the next hourly read.

#### Children of a hub

At every refresh of a hub, the child list is read in pages (`async_read_children`), then for a camera hub with `generalCameraManage` the list of the cameras it lists apart (`_async_general_list`), and the component list of the children whenever a listed child has components not yet known or a new firmware. A child the component list leaves out is asked for again at once when it is new, otherwise after a hold that grows with each list that left it out.

- **Online state**: each child takes `online` from the entry its hub lists: a camera from its boolean member, a sub-GHz device from `status` (`_STATUSES`: `online`, `offline`, `configured`); a child missing from a complete list is offline. A sub-GHz child's entry is published under `CHILD_ENTRY` in its snapshot.
- **Malformed entries** (`_usable`, `_relist`): an entry is malformed when one of the members that tell what the device is or whether it is within reach (`_ENTRY_TYPES`: `alias`, `category`, `device_alias`, `device_model`, `device_type`, `fw_ver`, `hw_ver`, `hw_version`, `mac`, `model`, `nickname`, `power`, `status`, `sw_ver`, `sw_version` and `type` as texts, `online` as a boolean) holds a value of another type; a `null` value counts as a missing member, not as a malformed one. `_usable` logs it once at warning level with the name of the member, never its value ("Entry of a paired device skipped, its member %s is malformed", through `log_unknown`). The entry is skipped for that list: the device keeps the entry, identity and reach it had, its firmware is not taken as changed, and it is not counted missing, since the list holds it. `malformed` counts the lists in a row that gave the device such an entry; once it reaches `removal_lists` (3), a sub-GHz child or a camera listed apart, whose state comes from its entry alone, goes out of reach (`online` false) rather than show stale readings, without being removed, while a camera relayed to keeps the reach of its last well-formed entry, online or offline. A well-formed entry sets the count back to 0 and brings the device back within reach as that entry tells. A device not yet known is adopted only from a well-formed entry of a list read in full. The diagnostics of the hub list such entries under `skipped` (see [Diagnostics](#diagnostics)).
- **Changes** (`changes`, a `TapoKasaChildChanges`): only a list read in full (`TapoKasaChildList.complete`) changes which children the hub has. A new device is added; a device missing from `removal_lists` complete lists in a row (3), or from one complete list after it was unpaired here, is removed. An incomplete list only updates the children it holds, so a lost page never removes nor hides a device; a list longer than `MAX_CHILDREN` adopts no device. An answer without the list itself is not a complete list, even from a hub with nothing paired, since camera hubs answer that way with devices paired too; a list present and empty is complete. The count of devices a camera hub announces in its identity (`child_num`) is used nowhere. `_async_read_components` returns whether the children may change: not while a child concerned still lacks its components and the latest component read, at this refresh or one before it within the hold, came without any list (`_unlisted_components`), which is logged at debug level ("Component list of the children answered without the list, so the children are kept as they are"); a failed component read, or one that leaves a child out, lets the child come without components. `list_state` (`TapoKasaListState`) and `hub_answers` report this state.
- **Cameras listed apart** (`_async_general_list`, `_follow_general`): sent with `SLOW` priority under `SLOW_READ_TIMEOUT`, with the hub as owner of the turn, unless the read is held back (`_due`) or refused for good (`_general_refused`). A dropped turn is no list and leaves the read due. The answer is read by `general_list`; an answer it cannot use (without the section of these cameras, or whose list member is no list) is no list and counts as a failure, a `TapoKasaResponseError`. A `TapoKasaMethodError` or a `TapoKasaInvalidParamsError`, whatever its code, in the answer of the method or at the top of the answer of the `multipleRequest` that carries the read (raised by `_async_batch` as the refusal of the batch), at any read while the read is not in `_answered` (the hub has not answered the list since the device was built, that is since the connection, nor since the `info` setter last saw another firmware, which a read of the identity of the hub reports: `_renewed` keeps the components of a device reached directly, read at the connection alone, so that they never change on a connection), as at the refresh that follows a read that timed out at setup, is a refusal for good from a hub that does not have the list: `_general_refused` is set, the failures and the due time of the read are dropped, so that `backoff` reports no hold of it, the refusal is logged once at debug level ("Cameras listed apart not read (%s): the hub does not have the list, asked again at the next connection"), never as a warning, since it tells nothing wrong with the hub, and the read is not sent again. A code of `RETRYABLE_CODES` at the top of that batch, `-40210` and `-1001` included, is a lost session instead (`_guard` with `batch`): `_async_attempts` sends the read again on a new session, and a read that keeps getting it raises `TapoKasaRetryableError`, one of the other failures. Any other failure (a `TapoKasaDeviceError` of another class, `TapoKasaRetryableError` included, one of these two refusals once the hub answered the list since, a `TapoKasaConnectionError` such as a time-out or a lost connection, a `TapoKasaResponseError` for an answer that cannot be decoded or used) is no list and counts as a refusal (`_record`, `_hold`): held back `_BACKOFF` × failures, given up after `_MAX_FAILURES` failures in a row, at which the latest list leaves the snapshot, then tried again after `_GIVEN_UP_HOLD` doubled at each further failure up to `_MAX_HOLD`; each such failure is logged at debug level ("Cameras listed apart not read (%s): asked again in %s seconds"). A list read but not in full is logged at debug level ("List of %s left incomplete by the device", with `getGeneralDeviceList`) by `answered_list` of the request layer (`client/protocol.py`, logger `custom_components.tapo_kasa.client.protocol`), the helper that logs an incomplete child list. Refused credentials are raised. An answer clears the count and puts the read in `_answered`. A new connection builds a new device, which asks at once, and a new firmware that a read of the identity of the hub reports clears the hold, `_answered` and the refusal for good (the `info` setter), so that the list is asked again within that refresh, before the reload such a firmware brings outside the setup of the entry. While the list is not read, `_follow_general` changes nothing but the count of lists not read in full: the cameras keep their entry, their reach and their device, and none is added or removed. While the list is refused for good, `_follow_general` also puts every known camera listed apart out of reach, without counting a list against it in `_general_absent`, and drops the latest list from the snapshot; `general_refused` reports this state. Every camera the list holds takes its entry (`_relist`, which skips a malformed one) and is within reach; only a list read in full adopts new cameras (kind from `device_type` by `_camera_kind`: `LENSED_KINDS` only, any other family logged once as "Device of family %s listed apart by a hub left to the hub"), within `MAX_CHILDREN` with the children, and counts those it misses, kept apart from the child list (`_general_absent`); the list is then kept in the snapshot under `GENERAL_CAMERAS` at `GENERAL_LIST_PATH`. A camera that the child list also holds is driven once, as a relayed child; one a complete child list adopts is replaced at once by the device relayed to. `general_state` reports the state of this list as `list_state` does for the child list, `None` only for a device that is not a camera hub with `generalCameraManage`.
- **Cameras listed apart as devices** (`general=True`): camera dialect, name `alias`, model `device_model`, MAC address `mac`, category from the entry, no components, no versions. `async_refresh` returns the snapshot without any traffic, `_applicable` is empty, and `async_call`, `async_native` and `async_read_now` raise `TapoKasaMethodError` without traffic. Within reach while the hub lists it (Unconfirmed: what its entry tells of its reach).
- **Pairing**: `async_start_scan()` and `async_scan_children(categories)` make the hub search for devices in pairing mode and poll the found devices every `_SCAN_POLL` (3 s) for the duration the hub announces (`_SCAN_WAIT` 28 s when it tells none, at most `_MAX_SCAN_WAIT` 120 s, plus `_SCAN_MARGIN` 10 s). The categories come from `CHILD_CATEGORIES` / `SMART_CHILD_CATEGORIES` through `scan_categories`, which gives a camera hub `camera` in place of the `ipcamera` it lists as accepted, each category once and in the order listed; a hub that tells none, or refuses the read, gets `SCAN_CATEGORIES` (smart hub) or `_CAMERA_SCAN_CATEGORIES` (`SCAN_CATEGORIES` with `camera` and `ipcamera`, camera hub). `async_add_children(found)` pairs them with the whole entries the scan returned (`scan_add`): a smart hub gets `add_child_device_list` with the latest scan answer that held a list, that list replaced by the devices found, and a camera hub gets `addScanChildDeviceList` with the list alone; nothing is sent when nothing was found; `async_remove_child(device_id)` unpairs a device. At most `MAX_CHILDREN` found devices are kept, each once as the hub listed it last; a found device whose identifier `_child_id` rejects is dropped, as in the child list.
- **Trigger logs**: `async_trigger_logs(requests, page_size)` reads pages of the trigger logs of several children in one query of `EVENT` priority, through `async_query_children`; each page gets its own time limit once the hub takes one relay per child, and an unusable page is replaced by an error naming `get_trigger_logs`.

#### Writes

| Method | Behaviour |
| --- | --- |
| `async_call(method, params)` | Runs one method through `TapoKasaProtocol.async_call` (relayed for a child) and returns its result: at `WRITE` priority within `DEFAULT_TIMEOUT`, or, for a method that only reads (its name starts with one of `_READ_PREFIXES`), at `STATE` priority without a time limit of its own (`_urgency`). |
| `async_native(verb, payload)` | Runs a `get`/`set`/`do` request, with the same priority and time limit rule, applied to the verb. |
| Offline child guard | A request whose method does not start with one of `_READ_PREFIXES` (`get`, `read`, `search`) raises `TapoKasaChildOfflineError` without traffic while the hub reports the child out of reach (`online is False`): the hub would only refuse it after a long wait. |
| Camera listed apart | Any request raises `TapoKasaMethodError` without traffic: the hub relays nothing to it. |
| Motor busy | A motor method (`_MOTOR_METHODS`, or a native `do` with a `motor` module) refused with `-64303` is retried once after `STOP_PATROL`. |
| Write then read | A write whose read of the same name (`set...` → `get...`) is in the plan has that read sent again at the next refresh, whatever its interval. |
| `async_close()` | Closes the protocol of a device reached directly, once its queries under way have ended; a no-op for a child. |

### Recordings listing

`TapoKasaRecordings(device, time_zone, *, player=None)` in `client/recordings.py` lists what the memory card holds, through the device layer (so a child is relayed by its hub):

- `async_user_id(refresh=False)`: playback client identifier from `getUserID` (`{"system": {"get_user_id": "null"}}`), read once and kept, asked twice when all identifiers are in use (`-71101`);
- `async_days(first, last)`: `searchDateWithVideo` with `playback.search_year_utility` (`channel: [0]`, dates as `YYYYMMDD`);
- `async_days_until(last)`: the newest days up to a date, as a `TapoKasaRecordingDays` (`days`, and `older`, the last day left to search or `None`). A device reached directly gets one search from 2000-01-01. A hub child is searched month by month, the newest first, since a hub gives up a long search and then answers empty for a while: 12 months at a time once some have recordings (`_MAX_MONTHS`), 20 s at most (`_SEARCH_LIMIT`), back to January 2022 (`_FIRST_HUB_MONTH`). A month that fails, or that is empty after 8 s or more (`_GIVEN_UP`), ends the search, and is raised when no day was found yet;
- `async_recordings(day)`: `searchVideoOfDay` with `search_video_utility` (`channel: 0`, `date`) for a device reached directly, `searchVideoWithUTC` with `search_video_with_utc` (`start_time` and `end_time`: local midnight of the day and one second before the next local midnight, in the device time zone) for a hub child; windows of 1000 indexes (`start_index`/`end_index`), at most 20 pages, read until a page comes short or brings nothing new.
- **Identity of the client** in a day search: `id`, the identifier kept (`KEPT`), a new one asked once (`RENEWED`), or `player_id`, the 32 hexadecimal digits of the random identity of the client (`PLAYER`, the `player` the media session carries, `TapoKasaMediaSession.player`, which the coordinator hands in; a listing given none draws its own). They are tried in that order, or `PLAYER` first for a device that took it in its latest day search (`_by_player`). `-71103` or `-71105` on the identifier kept renews it; `-71103` on a new identifier gives way to `player_id`. `-71105` on a later window, or with another identity than the one kept, means no result: a day without recordings on the first window, the end of the list on a later one.
- **Second search by Unix times**: a device reached directly whose search by date finds nothing on the first window (some firmware finds nothing by the date of a day that daylight saving time makes longer, which it still lists among the days with recordings) is searched once more with `searchVideoWithUTC`, with the identity it took. `-71105` again gives an empty day without any log; any other refusal gives an empty day too, logged at debug level ("Search of a day by Unix times refused, the day is listed without recordings: %s"); refused credentials, a lost session and a busy device are raised.

Each entry becomes a `TapoKasaRecording(start, end, video_type)` with datetimes in the device time zone; `span` gives back the Unix times the media session needs. A day search also selects the day for the media session, which sends nothing of a day not searched last. A result without a `playback` module raises `TapoKasaUnsupportedError`.

### Media session

`TapoKasaMediaSession(host, password, *, port=8800, child_id=None, mac="", timeout=DEFAULT_TIMEOUT)` in `client/media.py` is an async context manager owning at most two TCP connections to the media port: one that stills, thumbnails, recordings and the live preview share, and one of the speaker. Login is an HTTP digest on `POST /stream` with user `admin` and, as secret, the upper-case SHA-256 hash of the TP-Link account password when the challenge announces `encrypt_type="3"`, else (or after a refusal, on a new connection) the upper-case MD5 hash. The acceptance carries a key exchange (`_key_exchange`) from which the AES-128-CBC key and vector of the payloads derive: key MD5(`nonce:secret`), vector MD5(`username:nonce`), the secret being the hash accepted, or `FIRMWARE_SECRET` (`client/const.py`) when the key exchange names the account `none` (`_NO_ACCOUNT`). `player` is the random identity of the session (a UUID drawn once), which the requests of a hub child carry. A hub child is reached at the hub's host with `?deviceId=...&playerId=<player>&type=<sdvod|video>` and an `X-Client-UUID` header. Its recordings and thumbnails are asked first with `?camera_mac=<MAC>&type=download&playerId=<player>&media_type=<0|2>`, then with `type=sdvod`, by the device id, when the hub sends nothing (`_card_channels`, `_attempt`); the type that brought something is remembered for the session (`_card_stream`), and a busy code or a refused password is raised at once.

| Operation | Request | Used by the integration |
| --- | --- | --- |
| `async_snapshot(user_id=)` | `download`, media type 3 (live JPEG) | Yes: stills of `camera.py` (`_async_take_still`, through `_async_refresh_still`). |
| `async_thumbnail(start, user_id=)` | `download`, media type 2 | Yes: thumbnails served by `media_view.py`. |
| `async_download(start, end, user_id=)` | `download`, media type 0, yields decrypted MPEG-TS | Yes: recordings remuxed by `media_view.py`. |
| `async_live(hd=True)` | `preview`, yields decrypted MPEG-TS | No: live video is played over RTSP. |
| `async_talk(frames)` | `talk` with `mode: "aec"`, sends 8 kHz A-law in MPEG-TS packets (40 ms frames, 0.2 s lead) | Yes: speaker of `media_player.py`. |

The operations of the shared connection are serialised by a lock; a connection is kept for the next operation of the same kind and replaced for another kind. The speaker runs under a lock of its own (`_talk_lock`), on a connection opened for each playback and closed at its end, so that it never waits for a recording being downloaded nor for the live preview; the audio is first asked for once the device accepted the playback, so a refusal is raised before any audio is read, and the device is read during the playback, so a refusal or a closed connection interrupts it. Leaving the context closes both connections. Busy codes `-52405`, `-52407`, `-52417`, `-52435` (`MEDIA_BUSY_CODES`, `client/const.py`) mark a device that cannot serve a stream next to its other streams. `client/mpegts.py` provides `TapoKasaAudioExtractor` (follows PAT/PMT and reassembles G.711 A-law/mu-law PES of private stream types, used by `media_view.py`), `talk_header` and `talk_packets` (speaker stream on PIDs `0x1000`/`0x100`, stream type `0x90`). The wire protocol is in [media](../protocols/media.md).

### Video streams

`client/stream.py` is the only place that knows RTSP paths: `TapoKasaStream.HD` (`stream1`), `SD` (`stream2`), `SECOND_HD` (`stream6`), `SECOND_SD` (`stream7`) on port `RTSP_PORT` 554. RTSP is served only by a mains powered camera or doorbell (`TapoKasaDeviceInfo.streams`) that has a camera account. `rtsp_url(host, account, stream, port=RTSP_PORT)` gives the address of a stream, with an IPv6 host between brackets. The config flow gives it the camera account, percent-encoded in the address, for the check of that account, and never logs that address. A session of the relay gives `None` and logs in by digest.

### Relay

The live video, the recordings and the stills of the streams come from a relay that runs with the entry. It holds one RTSP session with the device per stream, whatever the number of readers, puts the times of the pictures right, and serves the stream at two addresses of the machine. What it does on the wire, with its times, its limits and the reason of each, is in [How the integration uses RTSP](../protocols/media.md#how-the-integration-uses-rtsp). The code is split so that each part is tested alone:

| Module | Class | Role | Knows |
| --- | --- | --- | --- |
| `client/rtsp.py` | `TapoKasaRtspWire`, `TapoKasaRtspMessage`, `TapoKasaRtspTrack` | The connection as messages and packets, for the side of the device and for the side of the readers alike; the description of a stream read (`parse_description`) and written (`write_description`) | The syntax of RTSP |
| `client/rtp.py` | `TapoKasaRtpClock`, `TapoKasaRtpPacket`, `TapoKasaRtpGroup` | Each packet numbered and dated for both addresses; the copies of the lead-in (`lead_in`) | One track. No connection, no clock of its own |
| `client/rtsp_session.py` | `TapoKasaRtspSession` | Login, opening, keep-alive and end of a session with the device. `async_play()` only ends with an error or a cancellation | The device and the camera account |
| `client/rtsp_feed.py` | `TapoKasaRtspFeed` | One stream: opens a session when somebody reads, keeps the latest group, tries again, ends after the last reader, tells its trouble | The session and its readers |
| `client/rtsp_player.py` | `TapoKasaRtspPlayer`, `TapoKasaLivePlayer`, `TapoKasaSegmentsPlayer` | One reader of a feed: begins with the latest group, in the form its address calls for, then hands over the packets as they come, and cuts a reader that is too slow | A feed and a connection |
| `client/rtsp_relay.py` | `TapoKasaRelay` | Local server: gives the addresses, checks the key, answers the requests of each connection and gives it the player its address calls for | The feeds and the connections |
| `relay.py` | `async_start_relay` | Starts the relay of an entry, hands it the background tasks of the entry, writes its troubles in the log | Home Assistant |

| Member of `TapoKasaRelay` | Role |
| --- | --- |
| `async_start()` | Opens the local port. The device is not called |
| `address(stream, outlet, *, wait=None)` | Local address of a stream, for a player (`TapoKasaRelayOutlet.LIVE`) or for the stream component (`SEGMENTS`). Asking for it allows the stream again after `hang_up`. `wait` is asked, as a reader of `SEGMENTS` gets its first picture, for the shortest segment that reader makes: the lead-in is made for it, and there is none for 0. The latest `wait` given for a stream stands until `hang_up` |
| `trouble(stream)` | Error the last session failed with, or the lock another stream met for a stream asked for during its pause. `None` once a key picture came, or when the stream was never played |
| `states()` | State of each stream played since the start (`TapoKasaRelayState`), for the diagnostics |
| `end_pauses()` | Ends the pauses between two sessions, so that a stream somebody reads is asked for at once. `async_setup_entry` has it called each time the device answers again (`async_listen_recovery`), since a restart ends the lock a device puts on its video |
| `hang_up(stream)` | Ends the session with the device and the readers, and refuses the stream until its address is asked for again |
| `close()` | Ends everything, at once |

Rules that hold the parts together:

- Nothing waits for the device to give an address, so asking for one never fails. A camera whose former stream is still ending gives its address after that end, `_STREAM_END_WAIT` at most, since `hang_up` would refuse one given before.
- The tasks of the relay are background tasks of the entry, so its unload cancels them, and `close()` leaves no timer.
- A trouble is one of the classes of `client/errors.py`. The feed keeps it as soon as it happens, since a still needs the reason, and tells it to the log at each failure from the second in a row on, or from the first on for a refused camera account and a locked device. The log makes one warning of each kind, and none of a missing picture while privacy mode is on.
- A lock is one of the whole device: a feed asks the relay (`lock`) whether another one is in the pause of a lock before it opens a session for somebody who asks, and gives that error at once when one is. The refusal of a camera account holds its own stream only.
- The relay never writes an address, a key, an account or a host in an error or in the log.

### ONVIF client

`TapoKasaOnvifClient(session, host, credentials, *, port=2020, timeout=DEFAULT_TIMEOUT, clock=..., nonce=..., announced_ports=True)` in `client/onvif.py` speaks the part of ONVIF the integration needs, with hand-written SOAP 1.2 envelopes posted through `async_post` and answers parsed by `defusedxml`:

| Method | ONVIF operation | Used by |
| --- | --- | --- |
| `async_set_time(now, *, tolerance=None)` | `GetSystemDateAndTime` for the DST flag, then `SetSystemDateAndTime` (UTC, time zone and DST flag left as they are), unless the clock read is within `tolerance` seconds of the time; the time the reading takes is left out of that error and added to the time sent. Returns whether the clock was set. | `clock.py`, clock button. |
| `async_subscribe(lifetime=120)` | `Unsubscribe` of a subscription already held, `GetCapabilities` / `GetServices` to find the event service once, `CreatePullPointSubscription`, a `Renew` with an absolute time when the device granted less than half the lifetime in relative form, then `SetSynchronizationPoint` (`_async_synchronize`) | `events.py`. |
| `async_pull(timeout=20, limit=100)` | `PullMessages` (`PULL_TIMEOUT` 20 s, `PULL_LIMIT` 100 messages; the HTTP exchange gets the pull timeout on top of the time limit of the client); `None` for a pull the device closed without answering (`ServerDisconnectedError` as cause, `_cut`), which leaves the subscription as it was; `events.py` tells a refused pull from a held one by the time it lasted, and asks for 5 s while the end of a repeated detection may have been lost (see [ONVIF events and repairs](#onvif-events-and-repairs)) | `events.py`. |
| `async_renew(lifetime=120)` | `Renew` | `events.py`. |
| `async_unsubscribe()` | `Unsubscribe`, the subscription forgotten first; never raises a client error (a failure is logged at debug level) | `events.py`. |

The clock is read with `GetSystemDateAndTime` (`_async_read_clock`) before the first token and before `async_set_time`: without a token first, then, when the device refuses that and the client has credentials, with one dated by the clock the device last told, or by the local clock before that. Only its offset to the local clock and its DST flag are taken. Every other request carries a WS-Security UsernameToken with a password digest dated by the device clock (offset kept in `offset`). Addresses announced by the device keep only their path and query on the host of the client (`rebase_address`), so credentials never leave for another host. A pull point keeps the port its address names (`announced_port`), with the port of the client as a fallback (`_pull_point`); a pull point that cannot be reached on its announced port (`ClientConnectorError` as cause, `_refused`) is asked again on the port of the client, and once that port answers, the subscription and every later pull point stay on it (`_settle`, `announced_ports` false, logged once at debug level as "ONVIF pull points refused on the ports the device announces, using port %s"); the factory of `events.py` hands `announced_ports` to the next client of the device.

`SetSynchronizationPoint` is optional: a `TapoKasaResponseError` or `TapoKasaConnectionError` is logged at debug level ("ONVIF synchronization point not set: %s") and keeps the subscription; refused credentials are raised. `synchronized` is the device time of the latest creation, renewal or synchronization point: `CurrentTime` of the answer of a creation or renewal, else the local time plus the clock offset, and the local time plus the offset after a synchronization point.

Each data item of a notification becomes a `TapoKasaOnvifEvent` (`topic`, `key`, `name`, `value`, `state`, `operation`, `time`, `source`); `key` is a `TapoKasaOnvifDetection` (`motion`, `person`, `vehicle`, `pet`, `line_crossing`, `intrusion`, `tamper`, `package_delivery`, `package_pickup`) looked up by `detection` in `ONVIF_TOPICS` by normalised topic and data item name (`*` matches any item); a detector topic of the rule engine the table does not list (`_DETECTOR_TOPIC`, `tns1:RuleEngine/<name>Detector/<name>`) takes the vendor items of the smart detections (`_TAPO_ITEMS`) and no other item. `item_state` reads `true` and `false` whatever their case, and `1` and `0` only for a data item named `Is` and a capital letter (`_DIGITS`, `_DETECTION_ITEM`). A pull or renewal fault raises `TapoKasaOnvifSubscriptionError` and forgets the subscription; refused credentials raise `TapoKasaAuthError`. See [events](../protocols/events.md).

### Ring listener

`TapoKasaRingListener` in `client/ring.py` is the single UDP socket bound to `0.0.0.0:20005` (`RING_PORT`) for the whole process. The ring announcement is a limited broadcast (to 255.255.255.255), which the system hands to every socket bound to the port with `SO_REUSEPORT`: the socket is bound with `reuse_port` where the system has the option (`hasattr(socket, "SO_REUSEPORT")`), so the port is shared with other listeners of the host, another program waiting for the same rings included, and each of them receives every announcement. `async_register(host, callback, lost=None)` resolves a host name once to its IPv4 addresses, opens the socket on the first registration and returns an unregister function; the socket closes with the last registration or `async_stop()`. A socket closed by an error withdraws every registration and calls the `lost` callback of each, so that its owner registers again, which opens a new socket; `async_stop()` and an unregister function call none. A datagram is dispatched only to the callbacks of its source address, each in its own event loop turn; its payload is never read. Datagrams from one address less than `RING_DEBOUNCE` (2 s) apart count as one ring. Failure to resolve (`OSError`, `UnicodeError`) or to bind (`OSError`, or `ValueError`, which the event loop raises when the system refuses the option) raises `TapoKasaConnectionError`.

## Home Assistant layer

The Home Assistant layer turns a `TapoKasaDevice` into a config entry, devices of the device registry and entities. It never builds a request by hand for a read: every value an entity shows comes from a snapshot the coordinator publishes, and every write goes through one helper of `entity.py`.

### Constants

`const.py` imports nothing from Home Assistant nor from the client package, so any module can import it without loading either.

| Constant | Value | Role |
| --- | --- | --- |
| `DOMAIN` | `tapo_kasa` | Integration domain. |
| `MANUFACTURER` | `TP-Link` | Manufacturer of every registered device. |
| `CONF_CONNECTION` | `connection` | Entry data key of the serialised `TapoKasaConnection` (port, encryption, dialect, HTTPS flag, login version), stored without the host. |
| `CONF_KIND` | `kind` | Entry data key of the kind of the root device, so that the options flow knows a camera, a doorbell or a smart hub without connecting, and that the entry of a hub is told from any other while neither is connected. It is stored with the identifier the device reports at login (Home Assistant's `CONF_DEVICE_ID`, `device_id`) by `_async_login` in `config_flow.py`, at every login of the config flow (a device added by hand or from its discovery, a reauthentication, a new address); the setup of the entry never writes either of them. |
| `CONF_STREAM_USERNAME`, `CONF_STREAM_PASSWORD` | `stream_username`, `stream_password` | Optional camera account (RTSP and ONVIF). |
| `CONF_TIME_SYNC`, `DEFAULT_TIME_SYNC` | `time_sync`, `False` | Option: keep the device clock on Home Assistant time (ONVIF for a camera, the control channel for a smart hub). |
| `TapoKasaParameter` | `move_step`, `ring_tone`, `ring_volume`, `ring_duration` | Parameters kept by parameter entities for the actions of other entities. |
| `TapoKasaSensitivity`, `SENSITIVITY_NUMBERS` | `low`/`medium`/`high` ↔ `"20"`/`"50"`/`"80"` | Word scale of detection sensitivities and the digits some detections take instead. |
| `DEFAULT_MOVE_STEP` | 15 | Initial pan and tilt step. The ring parameters start empty and fall back on the settings of the first doorbell. |
| `UPDATE_INTERVAL`, `BATTERY_UPDATE_INTERVAL`, `HUB_UPDATE_INTERVAL` | 30 s, 600 s, 5 s | Refresh period of a mains powered device, of a battery powered or sub-GHz device or a camera a hub lists apart, and of a hub that reports the state of sub-GHz devices. |
| `CHILD_REMOVAL_LISTS` | 3 | Complete lists without a device after which the hub lets it go (see [Devices a hub no longer lists](#devices-a-hub-no-longer-lists)), the child list for a paired device and the list of cameras listed apart for such a camera. |
| `CHILD_ADOPTIONS`, `CHILD_ADOPTION_WINDOW` | 64, 1 day | Most new devices of a hub registered within the window; the others wait. |
| `APART_MEMBERS` | `hub_recording` → `hub_storage_enabled`, `continuous_recording` → `plan_24h_record`, `backup_wifi` → `wifi_backup_enabled` | Entity key → member of the entry of a camera listed apart: the values no connection of the camera itself gives. |
| `UNPAIR` | `unpair` | Key of the button that unpairs a device from its hub. A hub gives it to every sub-GHz device and to no camera nor doorbell, so the registry tells the ones from the others by it. |
| `EVENT_PAGE_SIZE`, `EVENT_MAX_ENTRIES` | 10, 50 | Trigger log entries asked per page, and most entries gathered for one device before the oldest are dropped. |
| `EVENT_MIN_DELAY`, `EVENT_MAX_DELAY`, `EVENT_FAILURE_DELAY` | 1 s, 5 s, 30 s | Bounds of the pause between two trigger log cycles, and longest pause after failed cycles. |
| `EVENT_STALE_SECONDS` | 120 | Age, by the hub's clock, beyond which a trigger log entry is not fired. |
| `ATTR_DEGREES` | `degrees` | Event attribute of a dial rotation. |
| `ATTR_ALARM_TIME` | `alarm_time` | Event attribute of a doorbell ring: the time of the press, in UTC to the second. |
| `SIGNAL_NEW_DEVICE` | `tapo_kasa_{}_new_device` | Dispatcher signal (formatted with the entry id) sent when the devices of a hub's entry change (a device adopted, let go, given another coordinator as its owner changes, or deleted by the user), so that the platforms add or drop its entities and the ring registration follows. |
| `SIGNAL_INHERITED` | `tapo_kasa_{}_inherited` | Dispatcher signal (formatted with the entry id of the hub) sent, without argument, as an entry gives a hub the registry entities of a product, whose key is first added to those the hub has left to sort out (`async_inherited`): the hub plans a sweep, which records them and removes those nothing provides once the product was read (see [Entities through a change of provider](#entities-through-a-change-of-provider)). |

### Setup, unload and removal

`async_setup` (`__init__.py`) runs once, before Home Assistant sets any entry up:

1. it registers the entity services (`services.async_setup_services`);
2. it ends the removals of entries that a power cut left half stored (`async_end_removals`, see [Removals not stored in full](#removals-not-stored-in-full));
3. it follows the config entries for the enable of one (`_async_before_enable`, below).

`CONFIG_SCHEMA` declares a config-entry-only integration. `async_setup_entry` then runs, in this order:

1. **Key and registry**, before any traffic and without waiting for anything:
   - `entry_key(entry)` gives the unique id of the entry, the key of its device; an entry without one, which only storage edited by hand gives, raises `ConfigEntryError` (`missing_unique_id`).
   - `_async_enable_devices` enables the devices of an enabled entry whose `disabled_by` is `CONFIG_ENTRY`: they stay so when Home Assistant stopped after it stored the enable of the entry and before it stored that of its devices. A device the user disabled stays disabled.
   - The registry device is not placed here: until an entry has connected, the device of a camera a hub lists stays with that hub, which feeds it.
2. **Connect** (`_async_connect`): the shared session `async_get_clientsession(hass, verify_ssl=False)` (devices present self-signed certificates), the `TapoKasaConnection` rebuilt from `entry.data[CONF_CONNECTION]` and the host, and `async_connect` with the stored account and `removal_lists=CHILD_REMOVAL_LISTS`. The device opened must be the one of the entry: its MAC address is the unique id of the entry, or its identifier the one the entry stores (`CONF_DEVICE_ID`). Any other one, which the network gave the address of the device to, is closed and raises `TapoKasaOtherDeviceError` before anything is stored. When the device refuses with `TapoKasaUnsupportedError` carrying a scheme (its firmware moved to another login scheme) or with `TapoKasaCompatibilityError`, the device is identified again (logged at info level, "Identifying %s again because it refuses its stored login scheme"): first with `async_probe_spake` when it is not on `tpap` and the refusal is a compatibility refusal or names `tpap`, since its UDP announcement may still name the refused scheme; the device is opened with the SPAKE2+ parameters it offers, and only when it offers nothing, or refuses that login with `TapoKasaUnsupportedError` ("%s refuses the SPAKE2+ login it offers, identifying it in full"), with `async_probe` (with the stored port only when it is not in `AUTOMATIC_PORTS`). A camera refuses its older login the same way while its third-party compatibility setting is not applied to it and once it only speaks the SPAKE2+ login, so the SPAKE2+ login is taken either way: a camera that refuses `pake_register` itself raises `TapoKasaCompatibilityError`, which settles the cause without the full identification, and a camera whose setting is off takes the registration and refuses every proof, which is a refused account and starts the reauthentication, whose form names the setting. `renewed_connection` (`client/probe.py`) merges the result: it refuses another dialect or a weaker scheme (`_STRENGTHS`: smart `aes` < `klap` < `tpap`, camera `passthrough` < `tpap`) and keeps the highest login version. The connection is tried once more with the result. The parameters are stored after every successful login of the device of the entry, at the login version the device proved (`device.connection`, without the host), and only then: those of a transient or forged answer that no login confirms are never stored, a camera whose firmware was updated takes the secure login without being identified again, and the next identification is compared with the parameters of the latest successful login. What a flow stored in the entry while the device was being opened, such as another address with its parameters, is left alone. A compatibility refusal met while identifying the device again, or by the SPAKE2+ login it offers, raises the `third_party_compatibility` repair issue at once and is not counted. A `TapoKasaUnsupportedError` met there (no scheme found, a weaker or foreign one refused by `renewed_connection`, or a login refused with the found parameters) adds one to the entry's count in `_SCHEME_REFUSALS`, a `Counter` by entry id kept in `hass.data`, so in memory only: a restart of Home Assistant starts it over. The `login_scheme` issue is raised once the count reaches `_SCHEME_FAILURES` (2). The count is cleared by a successful setup and by the removal of the entry; a setup that fails for any other reason leaves it as it is. A first refusal that names no scheme is raised as it is, without identification and without being counted.
3. **Failure**. When the device cannot be reached (`TapoKasaConnectionError`) and a connected hub relays for it (`async_listing_hub` with `relayed=True`, by the stored identifier and the key of the entry), the outage of the entry ends (`async_follow_reachability` with a success) and `ConfigEntryNotReady` is raised with `relayed_by_hub`, which names the hub: the camera answers through that hub, so no outage counts. A hub that has not read its lists in its current setup relays for nothing yet, so an attempt made before it did fails with the plain connection error and counts, and the next one names the hub. Otherwise the reachability of the device is followed (see [Repairs](#repairs)), a lockout raises the `device_locked` issue; a refused account raises `ConfigEntryAuthFailed` (reauthentication starts); every other failure raises `ConfigEntryNotReady` with the translated reason (`unexpected_device` for another device at the address) and `retry_after`: the suspension for a lockout and 30 s for a login another one crossed (`retry_delay`), `_COMPATIBILITY_RETRY` (30 s) for a compatibility refusal.
4. **Success**: `entry.async_on_unload(device.async_close)` is registered; the reachability of the device is followed as a success, its scheme refusals are forgotten, and the issues of `_LOGIN_ISSUES` (`login_scheme`, `third_party_compatibility`, `device_locked`) are deleted. Of the entry data, a setup only writes the connection parameters: the kind and the identifier of the device (`CONF_KIND`, `CONF_DEVICE_ID`) come from the login of the config flow that added the entry, reauthenticated it or gave it a new address.
5. **Shared device warning** (`_async_warn_shared_device`): when the same device is also set up by an entry, neither ignored nor disabled, of the other integration that drives these products, recognised by its host, by its MAC address as unique id, or by a registry device of such an entry under the identifier of the device (a device paired with a hub of that integration is only known there by its identifier), a warning is logged, since the device serves only a few sessions and two clients logging in displace each other.
6. **Runtime data**: the root coordinator with the key of the entry, `TapoKasaHubCoordinator` for a hub and `TapoKasaCoordinator` for any other device, which is given the question whether a hub relays for the device (`relayed`, from `async_relayed`); for a hub a `TapoKasaCameraSearch` (see [Camera search](#camera-search)); then `TapoKasaRuntimeData(device, coordinators=root.coordinators, onvif=onvif_factory(...), events=..., triggers=TapoKasaHubEvents(...) for a hub, search=...)`; the event manager exists only when an ONVIF factory does. `async_register_root(root)` then makes the root known to the other entries, until the unload or the failure of this setup. `entry.async_on_unload(root.media.async_close)` closes the media sessions and refuses any later request for one. The [relay](#relay) of the live video starts here too (`async_start_relay`), before the platforms, since Home Assistant asks a camera for the source of its stream before it adds the entity; it is closed at the unload, when this setup fails and when Home Assistant stops. A local port that cannot be opened raises `ConfigEntryNotReady` (`live_video_unavailable`, placeholder `error`).
7. **Device registry**: `root.async_placed(async_place_root(hass, entry, device.info))`, unless the entry was disabled meanwhile: the only placement of the root, with the identity the device reported, which takes the device back from a hub that held it; see [Device registry](#device-registry).
8. **First refresh**: `async_config_entry_first_refresh` of the root coordinator. That of a hub starts with its `_async_setup`, which makes what the hub lists known to the other entries (`async_register_listing`), follows the entities other entries give it (`SIGNAL_INHERITED`) and reads its [record](#record-of-a-hub), then creates the coordinators of the children the hub lists. Each child's first refresh follows, one after the other since they share the hub's connection, with `ConfigEntryNotReady` caught and logged once at info level (`%s is unavailable: %s`): a sleeping battery camera must not hold the hub back, and the later refreshes only log a change. A refused login scheme or compatibility refusal met by these refreshes reloads nothing, since `async_schedule_reload` schedules nothing while the entry is set up. It fails the setup with `ConfigEntryNotReady`, which Home Assistant tries again with its backoff, at the root as at a child: the `ConfigEntryNotReady` of a child is raised again when the `__cause__` of the `last_exception` of its coordinator is `TapoKasaUnsupportedError` or `TapoKasaCompatibilityError`, since a child logs in on the connection of the hub.
9. **Platforms**: `async_forward_entry_setups(entry, _PLATFORMS)`.
10. **Background services**: the coordinator of a hub follows the changes Home Assistant signals for every config entry (`SIGNAL_CONFIG_ENTRY_CHANGED` → `async_follow_entries`, disconnected on unload; see [Coordinator](#coordinator)), the signal of the end of this very setup catching up with a change made meanwhile; `events.async_start()` when there is an event manager, otherwise the ONVIF repair issues of the entry are deleted (`async_delete_issues`), and that of the disabled sensors, unless the user ignored it and the entry still has the camera account (`async_leave_disabled_sensors`); with an event manager, the follow-up of the detection sensors left disabled (`async_follow_disabled_sensors`, see [Repairs](#repairs)); the trigger log poller (`triggers.async_start()`, stopped on unload); `async_start_clock` (time sync option); `async_start_rings` (doorbells); the search of the network of a hub (`async_setup_discovery`).

**Enable of an entry** (`_async_before_enable`). Home Assistant signals the enable of an entry (`ConfigEntryChange.UPDATED`, the entry `NOT_LOADED`) before it enables the devices of the entry, and then reloads, 30 s later, every other entry one of whose entities those devices kept disabled, such as the hub that provides the settings only its list holds. The listener enables the devices first, through `async_apply_placement`, which takes these entities away from their entry for the write, so nothing is left for Home Assistant to reload for.

**Unload.** `async_unload_entry` returns `None` after `async_unload_platforms_or_raise`; everything else was registered with `async_on_unload`: the connection of the device, its media sessions, what the entry makes known to the others and the registration with the ring listener, with the timer of its next attempt. The background tasks of the entry are cancelled with it.

**Removal.** `async_remove_entry` runs these steps, after which Home Assistant deletes the devices left to the entry, with what the entry has on them, and its repair issues, since each carries the entry's `config_entry_id`:

1. the devices of the entry are handed over (`_async_hand_over`, below) with the records of the connected hubs (`async_records`);
2. the outage of the entry is forgotten;
3. what it keeps of the devices of its hub is forgotten (`async_forget_children`): when they got their registry entry, the products whose entities it still had to sort out, and the record of the cameras and doorbells the hub lists, whose storage file is removed;
4. its scheme refusals are forgotten;
5. the converted recordings it cached are deleted (`async_remove_recordings`);
6. the entities that a disabled device left to the entry keeps disabled for other entries are taken off it (`async_free_entities`), so that the deletion of the device does not enable them, for which Home Assistant would reload those entries.

#### Hand-over of the devices of a removed entry

`_async_hand_over(hass, entry_id, records)` looks at each device the entry owns or has entities on, entities parked meanwhile included. The entry the device stands for (`_async_successor`) is the first of:

| Order | Entry | As |
| --- | --- | --- |
| 1 | The entry of the device it is linked to (`async_linking_entry`) | The device of a camera's own entry while its hub lists it: "Handing %s back to %s, which lists it" (info). |
| 2 | The entry whose key the device carries, or whose stored device identifier ends a link identifier the device carries (`async_standing_entry`), an enabled one first, never the entry of a hub | The device of a camera a removed hub owned in place of its own entry, disabled or unable to reach it. The key of that entry is added to the identifiers, since nothing else would tell, once the hub is gone, that the two are one product: "Handing %s back to its own entry, %s" (info). |
| 3 | Another connected hub that lists the product (`async_other_lister` with `taking=True`): its latest relay showed this very registry device and the latest read of its list got it in full with the product, or its latest relay left this very registry device to the removed hub, and no list it read in full since misses the product | The device of a camera two hubs list. The hub is told by the registry device it showed or left, never by the MAC address alone, since a hub may list another camera with the address a device is known by. |
| 4 | A hub whose record holds the product while the registry knows no device of that hub | The device of a hub added again just before a power cut, whose link was not stored. The record of any other hub tells nothing, since it keeps a product the hub let go. |
| none | | The device leaves with the entry, and Home Assistant keeps it as an orphan for a while. |

When the device goes to a hub whose record is given, that hub first gets the entities of the entry built on any name of the product (`async_inherit`; see [Entities through a change of provider](#entities-through-a-change-of-provider)), whichever of the two entries owns the device. A product the record knows as listed apart is the exception: its entities are given only when those of the removed entry hold one that a list apart feeds, as those of another hub that listed it apart do; the entities of the own entry of the camera go with that entry, since the hub shares none with it. A hub that is not connected gets no entity at an ordinary removal: they leave with the entry, and the hub creates its own at its next read.

The device is then moved, when the entry owns it, with `async_apply_placement`, and keeps its id, area, name and labels. A move Home Assistant refuses (`DeviceCollisionError`: the new owner has another device known the same way) is logged as a warning, "Could not hand %s back to %s, so its device leaves with its entry".

#### Removals not stored in full

Home Assistant stores its config entries about one second after a change and its registries 10 seconds after (180 seconds for a change made while it starts). A power cut in between brings back, at the next start, the devices and the entities of an entry removed just before; Home Assistant would then delete these devices soon after that start, before a hub that answers late could take them. `async_end_removals` ends each of these removals at `async_setup`, as Home Assistant ends any other, before an entry is set up:

1. it gathers the entry ids found on the devices known by an identifier of the integration and on the entities of the platform that no config entry has; without any, it stops there;
2. it reads the record of every hub entry that is neither ignored nor disabled. A record that cannot be read is left for the setup of its hub to report, and that hub gets the entities whatever it relays for. A disabled hub provides nothing, so it gets none;
3. for each of these entry ids, it hands the devices over as above, frees the entities of what is left, and clears the entry from both registries;
4. it writes the records, which hold what each hub has left to sort out from then on.

The device of a hub added again meanwhile goes with the removed entry, and so do the links of other devices to it, as at any removal: the new entry has the device back once it connects, and then links those the hub lists.

#### Deletion of a device by hand

`async_remove_config_entry_device` lets the user delete a device of the entry, or refuses with a translated `HomeAssistantError` that Home Assistant shows as it is, naming the device and the hub as the registry shows them (`shown_name`: the name the user gave, then the registry name). Home Assistant asks the entry that owns the device only. The first row that applies decides:

| Device | Outcome |
| --- | --- |
| The root of the entry: it carries the unique id of the entry | Refused: `remove_root_device` ("{device} stands for its config entry and cannot be deleted on its own: delete the config entry instead"), or while the device is linked to a hub `remove_listed_root_device` ("{device} is listed by {hub}: detach it from the hub in the Tapo app, then delete its config entry") |
| Listed by the hub of the entry (`_async_child_refusal`). Entry loaded: the coordinator that stands for the device tells it alone, while the latest read of its list (the child list, or the list of cameras listed apart for such a camera) got the list in full and holds it (`removal_refusal`, `listed_in_full`); without a coordinator, as while a relay replaces it, the latest relay showed the product with this device and the latest read of its list, in full, still holds it (`TapoKasaHubListing.lists`). Entry not loaded: the device is linked to the root device of the hub | Refused: `remove_paired_device` for a sub-GHz device ("{device} is still paired with {hub}: unpair it with its Unpair device button or in the Tapo app, after which it leaves Home Assistant by itself or can be deleted"), `remove_paired_camera` for a camera or doorbell of the child list ("{device} is still paired with {hub}: unpair it from the hub in the Tapo app, after which its device stays in Home Assistant, to be deleted or set up on its own"), `remove_listed_camera` for a camera listed apart ("{hub} still lists {device}: remove it from the hub in the Tapo app, after which its device stays in Home Assistant, to be deleted or set up on its own"). Without a coordinator the record tells a camera listed apart, then the registry a sub-GHz device by its unpair button, enabled or not (`async_unpairable`); any other is a camera or a doorbell of the child list |
| Standing for another entry of the integration, disabled or not, that has no other device (`async_standing_entry`) | Refused: `remove_root_device`: the deletion would give that entry a new device |
| Listed by another connected hub (`async_other_lister`: its latest relay showed this device and its latest list, in full, holds it), within reach or not | Refused: `remove_listed_camera` with the name of that hub, which takes the device over |
| Any other with a coordinator, the entry being loaded: missed by the latest complete list, or whose latest list read was not in full, as when the read of the list failed or was refused for good | Its coordinator forgets it (`async_forget`: the coordinator and its entities go, and none comes back until a list read in full after the deletion holds the device again). Once its media session is left, the deletion is weighed again from the first row, for the entry that owns the device then: the hub may have listed it again, or an entry of its own taken it |
| Any other | Allowed: the repair issues of the device are deleted with it, and the entities it keeps disabled for other entries are taken off it (`async_free_entities`) |

The record of the hub is read for the second row, when no coordinator stands for the device; a file Home Assistant cannot read raises `record_unreadable` in place of the refusal.

### Runtime data

`TapoKasaRuntimeData` (`coordinator.py`, frozen dataclass) is `entry.runtime_data` for `type TapoKasaConfigEntry = ConfigEntry[TapoKasaRuntimeData]`:

| Field | Content |
| --- | --- |
| `device` | The `TapoKasaDevice` reached directly; owns the transport. |
| `coordinators` | Device id → `TapoKasaCoordinator`, the root first, then the children of a hub, held ones included. The dictionary is the root coordinator's own: children are added and removed while the entry runs. |
| `onvif` | Factory of `TapoKasaOnvifClient` for the device reached directly, `None` unless it streams (`info.streams`) and the entry has a camera account. |
| `events` | `TapoKasaEventManager`, `None` without ONVIF. |
| `relay` | `TapoKasaRelay` of the live video, `None` unless the device streams (`info.streams`) and the entry has a camera account. |
| `triggers` | The trigger log poller of a hub (`TapoKasaTriggerPoller` protocol: `delay`, `last_cycle`, `batching`, `armed(child_id)`, `register(child_id, listener)`, `async_start`, `async_stop`), `None` for any other device. |
| `search` | The search of the network of a hub (`TapoKasaSearchState` protocol: `waiting`, `found`, `others`, `last_search`, `swept`, `offered`), `None` for any other device. See [Camera search](#camera-search). |

**Media service** (`media.py`). The root coordinator starts the `TapoKasaMedia` of the entry, which the coordinators of the children share (`coordinator.media`). It keeps one `TapoKasaDeviceMedia` per device, a media session with the listing of its recordings, created on first use under an `AsyncExitStack` and left when the device is let go. The platforms and the recording view ask the coordinator for it (`coordinator.async_media()`), which calls `async_get(device, snapshot, *, host, password, dropped)`. The media session logs in with the entry password and relays through the hub for a child (`child_id`); the recordings listing uses the device time zone (`TIMEZONE` zone id, else the Home Assistant one) and the `player` of the media session as the identity of the client (`player_id`). It is refused with a translated `HomeAssistantError`:

| Key | When |
| --- | --- |
| `unexpected_device` | While another device answers at the address of the entry (`displaced`): both may take the same account, and its images would pass for those of the device. |
| `media_closed` | After the unload of the entry (`async_close`). |
| `request_failed` | Once the coordinator was dropped, even while the call waited for its turn: the device went to another entry, left the hub or gets another coordinator. |

**Between entries.** The entry of a camera and the entry of a hub that lists it have to know each other's state. No entry reads the `runtime_data` of another one, which stays set after a failed setup. Two registries in `hass.data` tell what the connected entries keep, each written through `async_make_known` until the unload or the failure of the setup: the root coordinators (`_ROOTS`, `async_register_root`) and what each hub lists (`_LISTINGS`, `async_register_listing`, a `TapoKasaHubListing`). The state of the config entry tells the rest.

What outlives a reload is kept in `hass.data` as well: by entry id, the outages (`_OUTAGES`, `issues.py`), the adoption times (`_ADOPTIONS`, `hub.py`), the keys left to sort out and the record stores (`_INHERITED`, `_RECORDS`, `record.py`) and the scheme refusals (`_SCHEME_REFUSALS`, `__init__.py`); by entity id, the entities parked during a move, with the entry each one goes back to (`_PARKED`, `handover.py`); by registry device id, how many times its recordings were erased in this run (`_ERASURES`, `media_view.py`); the groups of registry device ids a warning given once per run was already about (`_DUPLICATES`, `placement.py`); and the ring listener that every entry shares (`_RINGS`, `rings.py`), which holds the socket of UDP port 20005 while an entry has a doorbell registered. Nothing else in it holds a client or a connection.

| Question | Function | Module |
| --- | --- | --- |
| Which entries stand for a product a hub lists, and which one owns its device | `async_claiming_entries`, `async_product_entries` | `products.py` |
| Which products do the other entries hold, and which of them are unable to reach their device or starting | `async_held_products` | `products.py` |
| Which hub is a device linked to, and which entry does a device stand for | `async_linking_entry`, `async_standing_entry` | `products.py` |
| Does a hub show the device it links | `async_shows` | `listing.py` |
| Which other hub shows a product or takes it up, and which one lists a registry device | `async_showing_hub`, `async_other_lister` | `listing.py` |
| Which hub lists the device of an entry, and does one relay for it | `async_listing_hub(relayed=...)`, `async_relayed` | `listing.py` |
| What does a connected hub list, and what do the connected hubs record | `async_listing`, `async_records` | `listing.py` |
| Does another hub keep a coordinator for a product | `async_keeps_coordinator` | `roots.py` |
| Which coordinator is the root of an entry, and which one stands for a device in the entry that owns it | `async_root`, `async_standing_coordinator` | `roots.py` |

Other helpers several modules share:

| Module | Helpers |
| --- | --- |
| `coordinator.py` | `entry_key`, `memory_card`, `card_inserted`, `read_in_full(hub, general=)`, `listed_in_full(hub, child)` |
| `failures.py` | `translation`, `error_translation(err)`, `credentials_refused(err)`, `transient(err)`, `lockout_delay(err)`, `retry_delay(err, interval)`, `lockout_minutes(err)` |
| `issues.py` | `entry_scope`, `async_raise_lockout_issue`, `async_follow_reachability` |
| `products.py` | `shown_name(device_entry, default)`, `keyed_entries`, `root_aliases`, `linked_ids`, `listed_under` |
| `roots.py` | `hub_name`, `async_drop_device` |
| `placement.py` | `build_device_info` |
| `hub.py` | `async_forget_children` |

### Config flow

`TapoKasaConfigFlow` (`config_flow.py`) stores in `entry.data` the host, the account (`username`, `password`), the serialised connection, the kind and the identifier of the device and, optionally, the camera account. The unique id of the entry is the MAC identifier of the device, the key of its registry device. Schemas are probatio constants (`_ADDRESS_SCHEMA` with host and optional port from 1 to `HIGHEST_PORT`, `_CLOUD_PASSWORD_SCHEMA`, `_ACCOUNT_SCHEMA`, `_STREAM_SCHEMA`, `_OPTIONS_SCHEMA`); every field has a `data_description`.

| Step | Shown when | What happens |
| --- | --- | --- |
| `user` | Manual setup. | Host and optional port; an invalid host gives `invalid_host`. |
| `probe` (progress) | After an address. | `_async_identify` runs `async_probe` as a progress task ("Identifying the device at {host}"), then `device_kind` on the family when the probe revealed one. A family the client does not drive gives `unsupported_device`; a compatibility refusal `third_party_compatibility`; a lockout `account_locked`; no answer `cannot_connect`. A failure goes back to the address form with the error, and is logged at debug level ("Identification of the device failed: %s"). |
| `identified` | After a successful probe. | `_async_claim`: when the probe revealed a MAC address that tells a device apart, it becomes the unique id (`mac_identifier`) and an existing entry aborts with `already_configured` (its host updated); without one, an entry with the same host and port aborts. An address of all zeros or all ones counts as none (`accepted_mac`), here as at the login. A reconfiguration goes on only when the address is the one of the entry (`unique_id_mismatch` otherwise, before anything is sent with the stored account), or when there is none, and then logs in with the stored account instead of asking. |
| `cloud_password` | Camera dialect. | Password of the TP-Link account, user name fixed to `admin` (`_ADMIN`). The text also asks to turn on Third-Party Compatibility in the Tapo app before going on. |
| `account` | Smart dialect (chimes, smart hubs). | E-mail address and password of the TP-Link account. |
| login (both) | | `_async_login`: `async_connect(..., retries=0)`; if the device refuses by announcing another scheme (`_announced_scheme`), one more attempt with that scheme, without spending another attempt on the account. Error keys (`_error`): `account_locked` (placeholder `minutes`), `invalid_auth`, `login_crossed` (another login crossed this one: the user sends the form again), `third_party_compatibility`, `login_scheme` (a scheme the client cannot use, at login), `unsupported_device`, `cannot_connect`; the failure is logged at debug level ("Login to the device failed: %s"). Then `_async_recognise` tells which device logged in, in this order. The identifier read at login is the one the updated entry stores: the update goes on, whatever MAC address the device reports, as the setup of the entry would. It is the one another entry stores, in a flow that adds a device: the flow stops there with `already_configured`, that entry taking the new host under the rules of its source. Otherwise the MAC address read at login outweighs the one of the probe, of the lease or of the search: the flow goes on under it and looks for the hub that lists the device again, an entry that has it aborts the flow, an update aborts with `unique_id_mismatch`, and a device the camera search found under another address aborts with `unsupported_device`. A device that reports no address that tells it apart keeps the one it was found or identified with, and gives `unsupported_device` without any. The connection is stored with the login version the device proved. The kind and the identifier of the device read at login are stored (`CONF_KIND` with the value of `info.kind`, `CONF_DEVICE_ID` with `info.device_id`), by every flow that logs in: user, discoveries, reauthentication and new address; the reconfiguration of the camera account alone does not log in and keeps the stored values. |
| `stream` | New device whose `info.streams` is true. | Optional camera account. Both fields or none (`incomplete_stream_account`); checked with `async_check_stream_client_error` on the SD RTSP address (`_STREAM_ERRORS`: `invalid_stream_auth` for a refused account, `stream_locked` for a request turned down as a bad one, which is how the stream integration reports a locked device, without the words of its answer; otherwise `cannot_connect_stream`; "Video stream of the device not opened: %s", debug, with the error code alone, since the address holds the camera account). Then the entry is created with `title = info.name` (or the host). |
| `dhcp`, `integration_discovery` | DHCP matchers of `manifest.json`; the [camera search](#camera-search) of a hub entry. | See [Discovered devices](#discovered-devices). |
| `discovery_confirm` | A discovered device. | Confirmation, then `older_login` when it applies, then `cloud_password` or `account`. The hub that lists the device and the name shown are looked up each time the confirmation is (`_async_describe`), so a hub set up after the discovery is named, and a device named in Home Assistant since takes that name. |
| `discovery_confirm_hub` | A discovered device whose MAC address a connected hub lists (`async_listing_hub`, cameras listed apart included). | The same with the name of the hub: set up on its own, the camera stays one device in Home Assistant, linked to the hub, which keeps adding what only it lists. The text tells that the device will not show twice, and which accounts the next steps ask for. A device a hub lists that does not speak the camera dialect aborts with `unsupported_device` instead of being shown: the login of the other dialect would hand the e-mail address of the account to a host that only claims to be a camera of the hub. |
| `older_login` | A discovered device whose login exposes the password before the device proved that it knows it (`TapoKasaConnection.exposes_password`: the `aes` scheme, or `passthrough` with a login version below 3 or unknown). | The user is asked to check in the Tapo app that the address is the one of the device: anything on the network may answer in its place and receive a form of the password that can be used again. Never shown for an address the user typed, nor for an entry being updated. |
| `hub_confirm` | After the login of a discovered device that no hub was found to list by its MAC address, when a connected hub lists the identifier or the MAC address the device reported at login (Unconfirmed: that some camera hub firmware lists a camera with the MAC address of the hub). | A confirmation with the name of the hub, then `stream` or the entry. Without such a hub, the flow goes on at once. |
| `reauth` / `reauth_confirm` | Started by `ConfigEntryAuthFailed` or by a refused account during a write. | Same login form with the stored user name suggested; a different device aborts with `unique_id_mismatch`; success updates and reloads the entry (`async_update_reload_and_abort`). |
| `reconfigure` | Menu when the entry can take a camera account (`_takes_camera_account`: it has one, or it is loaded and its device streams); otherwise goes straight to `reconfigure_host`. | `reconfigure_host`: new address, probe (`renewed_connection` against the stored connection), stored account login. Another device aborts with `unique_id_mismatch`: before the login when the identification announces a MAC address, so that it never receives the stored password, else after it. `reconfigure_stream`: change or remove the camera account; the options are dropped from an entry left without one. |

**Forms of an existing entry.** The forms that update an entry (`reauth_confirm`, `reconfigure_host`, `reconfigure_stream`) take over its data each time they are shown and submitted (`_load_entry`), never once for the whole flow: DHCP discovery may move the entry to another address while a form waits, and Home Assistant reloads a moved entry only when it is loaded or in setup retry, so the form of an entry whose setup failed stays open. The account is therefore checked at the address the entry has at that moment, and the entry keeps that address. The address form that comes back with an error is the exception: it keeps the address and the port typed, and its next submission starts from the data of the entry again, so nothing learnt of the host typed before, its login scheme and version, counts against the device of the entry.

#### Discovered devices

Both discoveries end in `_async_step_discovered(host, mac, name, hostname)`:

1. **Known device.** The announced MAC address becomes the unique id of the flow at once (`raise_on_progress`), before anything is sent to the device: an entry with it only gets the new host, and aborts the flow with `already_configured`. A DHCP lease updates any entry. The camera search updates only an entry in setup retry stored under an IP address, once the attempt under way ended, since any host may answer the search in the name of a device whose entry works.
2. **Identification** (`async_probe`). A failure aborts with its key and placeholders (the abort keys of `translations/en.json` mirror the error keys: `account_locked`, `cannot_connect`, `invalid_auth`, `third_party_compatibility`, `unsupported_device`).
3. **Consistency.** A device found by the search that identifies under another MAC address aborts with `unsupported_device` ("Dropping a device that is not the one its discovery tells", debug), as does, once the confirmation is shown, one a hub lists that does not speak the camera dialect.
4. **Name** shown (`title_placeholders` `name` and `host`): the name of the registry device of the product when there is one (`shown_name`), which a hub may have named, else the one the discovery gave (the name on the hub for a camera it lists, the announced model for another device), else the identified model, else the start of the DHCP host name when it reads as a model, else `TP-Link`.
5. `discovery_confirm`, or `discovery_confirm_hub` when a hub lists the MAC address.

An entry added this way takes the registry device the hub keeps for the camera once it has connected: `async_place_root` finds it by the MAC identifier, or by the link identifier under the hub made from the identifier the login stored, so nothing the user set on it is lost and no second device appears.

#### Options

Options (`TapoKasaOptionsFlow`, an `OptionsFlowWithReload`, step `init`) are offered (`async_supports_options_flow`) to the entry of a camera or a doorbell (the kind stored in its data, `CONF_KIND`, is one of `LENSED_KINDS`) and to the entry of a hub of the smart dialect (`_smart_hub`, from the stored kind and dialect). The answer comes from the stored data alone, since Home Assistant asks once for the life of the entry and keeps the answer through every reconfiguration and reload; an entry whose data hold no kind, such as an ignored entry, which has no data, gets no options flow. The form has one field, `time_sync` (`_OPTIONS_SCHEMA`), shown when `_takes_options` accepts the data of the entry: with a camera account, or for a smart hub; the entry of a camera or a doorbell without a camera account aborts with `camera_account_required`, since its clock is set under that account.

### Coordinator

`TapoKasaCoordinator(hass, entry, device, *, key, hub=None, owner=None, relayed=None)` (`coordinator.py`) is a `DataUpdateCoordinator[TapoKasaSnapshot]`, one per device of an entry: the root and each child of a hub. The coordinator of a hub is a `TapoKasaHubCoordinator(hass, entry, device, *, key)` (`hub.py`), a subclass that also brings the devices the hub lists in line. Only the root's is given to Home Assistant with the config entry, which shuts it down at the unload; a child's is created and shut down by the root.

| Coordinator | Arguments | Role |
| --- | --- | --- |
| Root of a hub (`TapoKasaHubCoordinator`) | `key` = unique id of the entry | Reads the hub and runs the [relay](#relay-of-a-hub) |
| Root of any other device | `key` = unique id of the entry, `relayed` = what tells whether a hub relays for the device (`async_relayed`) | Reads the device reached directly |
| Child the hub owns | `key` = product key, `hub` = the root, `owner=None` | Reads the device through the hub (nothing of its own for a camera listed apart and for a sub-GHz device, whose values come with the lists) |
| **Held** child (`held`) | The same with `owner` = id of the entry that owns the registry device | Has no refresh interval and sends nothing: `_async_update_data` returns the snapshot the lists of the hub feed. It only provides the entities whose value comes from a list (`_HUB_LISTS`: `CHILD_ENTRY`, `GENERAL_ENTRY`) and is no source of rings, repair issues or identity |

| Attribute | Meaning |
| --- | --- |
| `identifier` | The product key, on which the unique ids of the entities are built |
| `link` | The link identifier under the hub, `None` for a root |
| `scope` | Scope of the repair issues and of the ring signals (`entry_scope`, see [Repairs](#repairs)) |
| `device_id` | Registry id of the device, given by the latest placement; it never changes, whichever entry owns the device |
| `provided` | Unique ids of the entities the platforms gave the device, disabled ones included, which the sweep reads |
| `awaited` | One callable per platform, which gives the description keys of the entities that a read the device has not answered yet may still bring: the sweep spares them |
| `forgotten` | Device ids the user deleted, shared by the coordinators of the entry, which get no coordinator until a list read in full after the deletion holds them again |
| `dropped`, `kept`, `settled` | Its entities were taken out of Home Assistant; the entry still stands for the device with it; its entry is loaded and the device answered a refresh |
| `unlisted` | The latest list of the hub read in full misses the device. Whether the latest read of a list got it in full, and holds a child, is told by the functions `read_in_full(hub, general=)` and `listed_in_full(hub, child)` |
| `failures` | Failures in a row of the refresh |
| `displaced` | A refresh of the root met another device at the address of the entry, and none reached the device since (see below) |
| `media` | Media service of the entry, the one of the root (see [Runtime data](#runtime-data)) |
| `record` | Root of a hub: the `TapoKasaRecord` of the cameras and doorbells the hub lists (see [Record of a hub](#record-of-a-hub)) |
| `listing` | Root of a hub: the `TapoKasaHubListing` the other entries read (table below) |

What a hub lists, as the other entries follow it (`TapoKasaHubListing`, `listing.py`), written at each relay:

| Member | Meaning |
| --- | --- |
| `shown` | Device id → registry id of the cameras and doorbells the latest relay showed, those whose list that relay read in full and holds them, with a coordinator or not; `None` before the first relay of the setup |
| `elsewhere` | Device id → registry id of those left to another hub |
| `waiting` | Device ids that wait for an earlier listing of the product to go |
| `doubles` | Device id without coordinator → device id of the other listing of the same product, which shows it |
| `shows(child)`, `takes_up(child)` | The latest read of its list, in full, holds the child; the hub left it to another hub and no list read in full since misses it |
| `lists(registry_id)`, `takes(registry_id)` | The same for a registry device: the latest relay showed a child with it that the hub still shows; the latest relay left it to another hub, and the hub takes it up once that one lets it go |
| `linked(device_id)`, `async_keys(kept)` | The link identifier of a child; the key of each child and the children that wait (see [Identity and keys](#identity-and-keys)) |

- **Interval** (`_refresh_interval`): `BATTERY_UPDATE_INTERVAL` (600 s) for a battery powered or sub-GHz device and for a camera a hub lists apart, which reads nothing itself; `HUB_UPDATE_INTERVAL` (5 s) for a smart hub and for a camera hub that has sub-GHz children (it alone reports their state); `UPDATE_INTERVAL` (30 s) otherwise; none for a held child. It is computed again after each successful refresh, since the children of a hub and the power source of a hybrid doorbell change. `always_update=False`, so an unchanged snapshot notifies nobody.
- **Initial data**: the device's current snapshot, so entities can be built before the first refresh ends. A hub reads its [record](#record-of-a-hub) before its first refresh (`_async_setup`).
- **Wanted reads** (`_wanted`): the queries the coordinator's listeners registered as their context (`description.query`), plus `SHARED_QUERIES` (capabilities and settings read by several platforms, such as `ALARM_CONFIG`, `STORAGE`, `CLOCK`, `SMART_TIME`, `SMART_ALARM_TYPES`) and `COMPANION_QUERIES` (reads that come with another: `FIRMWARE_LATEST` brings `FIRMWARE_STATUS` and `AUTO_UPGRADE`; `SMART_LATEST_FW` brings `SMART_FW_DOWNLOAD`, `CHIME_FW_DOWNLOAD`, `SMART_AUTO_UPDATE`; `MUSIC_CONFIG` brings `MUSIC_LIST`). They are passed as `wanted` to `device.async_refresh` by every coordinator, the root's and each child's alike, so a disabled entity costs no request. The device still sends a read nobody wants until it has answered once (so that the entities it brings get created, and again after a new firmware or component list), and always sends `INTERNAL_QUERIES`, which the device layer itself needs.
- **Update** (`_async_update_data`): `device.async_refresh(wanted, wait=...)` (a refresh asked for a camera behind a hub waits for its state). A read dropped before it was sent (`TapoKasaDroppedError`: its turn at the hub came too late, or the connection closed) keeps the data and counts neither as a success nor as a failure ("Nothing read from %s, its requests were dropped", debug). On success (`_async_succeeded`), unless the entry no longer holds the coordinator: the listeners of `async_listen_recovery` are called when refreshes failed before, or when a read ran out of time before it was answered (`silences` of the protocol layer; a lost session does not count, since each login of another client ends it), the memory card issue is followed, the registry entry updated, and for the root the `device_locked` issue deleted, reachability followed, the children followed and the firmware and the power source followed. On failure (`_async_failed`): `async_handle_failure`, reachability for a mains powered root, `ConfigEntryAuthFailed` for a refused account; a first failure that may clear by itself (`transient` of `failures.py`: a connection or response failure, or a refusal of the device other than of its login, but not another device at the address) within `_KEPT_INTERVALS` (2) intervals of the last success keeps the last snapshot ("Keeping the last readings of %s through: %s", debug); otherwise `UpdateFailed` with the translated reason and the `retry_after` of `retry_delay`: the suspension for a lockout, 30 s for a login another one crossed unless the interval of the device is longer.
- **Another device at the address** (`displaced`). A refresh of the root that raises `TapoKasaOtherDeviceError` sets it, for the root and its children, and the next successful refresh ends it: one that nothing answers does not tell that the other device left. The entities are told at once, even when the device was out of reach already. Meanwhile `async_media` refuses the media service, the camera entity offers no stream and no still and stops the stream it had, the event manager holds no ONVIF subscription, and the clock keeper skips its turns: both devices may take the same account.
- **What a failure starts** (`async_handle_failure`): suspended logins raise the lockout issue; `TapoKasaUnsupportedError` or `TapoKasaCompatibilityError` schedule a reload of the entry ("it no longer accepts its login scheme"), none while the entry is set up; a connection failure of a root that is no hub, once its entry is loaded and unless it installs a firmware, schedules one reload per streak when a hub relays for the device ("a hub relays it", see [Relayed takeover](#relayed-takeover)). The reasons are those of the log line "Reloading %s because %s", and a reload is scheduled once whatever asks for it (`async_schedule_reload`).
- **Children** (root of a hub): `_async_follow_children` within each successful refresh, see [Relay of a hub](#relay-of-a-hub). Each child coordinator follows the end of the hub's refresh (`async_follow`): it publishes the new list entry, held or not, notifies its entities when its `online` state changes and logs the change once ("%s is out of reach of %s", "%s is within reach of %s again", info).
- **Other entries** (`async_follow_entries`, root of a hub): connected to `SIGNAL_CONFIG_ENTRY_CHANGED` for the life of the entry. A change of an entry of another integration is left alone: a helper that follows an entity removes its own entry with it, in the middle of the removal of the entry of another hub. Any other change plans a sweep. When the products other entries hold differ from those of the last relay, or when an entry that was starting then has connected since, `_async_relay` runs as a background task of the entry, so a device changes hands as soon as an entry for it is added, updated, set up, fails, recovers, is disabled, enabled or removed, without waiting for the next refresh of the hub. An entry that starts or unloads changes nothing until its setup ends.
- **Firmware** (`_async_follow_firmware`, root only): the version of the setup is kept (`_firmware`); a version read while the entry is being set up, or the first version of a device that reported none, becomes it; a different version read while the entry is loaded schedules one reload ("its firmware changed from X to Y"); a version read in any other state, and a read without a version, change nothing. `reloading` tells it, for a child through its hub; the firmware entity skips its planned check meanwhile. A child needs no reload: the hub reads its components again when it lists it with another firmware.
- **Power source** (`_async_follow_power`, root only): the entry sets up the stream, the events and the interval of the device by `battery_powered`, which a hybrid doorbell changes when it goes from its battery to its wiring kept always on (`power` or `power_mode` containing `ALWAYS`) or back. The source of the setup is kept (`_battery_powered`); a different source read while the entry is loaded schedules one reload ("it runs on its wiring", or "it runs on its battery"). For the firmware and the power source alike, `_async_taken_by_setup` tells whether a change is the setup's own (read while the entry is set up, which takes it), schedules the reload of a change read once the entry is loaded, and leaves one met while the entry is unloaded to the next setup.
- **`online`**: `device.online` (the hub reports the child reachable) and, for a child, the hub coordinator's `last_update_success`. A device whose list is not in the snapshot of the hub (never read in full, given up after refusals in a row, or refused for good) is never `unlisted`. `failure_translation`: `child_removed` for an unlisted child, otherwise the translation of its last failure. `removal_refusal(device, hub)`: the translated refusal of a deletion while `listed_in_full` (see [Deletion of a device by hand](#deletion-of-a-device-by-hand)), `None` otherwise.
- **Write locks**: `write_locks` holds one `asyncio.Lock` per query, taken by every write made through `_async_write`, from the read of the object when the write sends it back (`rewrite`) to the end of the write, so that a write never builds on an object another one is changing. The requests sent otherwise do not take it (thermostat, lights, child lock and LED with a fallback request, buttons, recording schedule, clock of a hub): none of them sends back a member another entity writes.
- **Registry follow-up**: after a placement (`async_placed`) and when the name, model, hardware or firmware version changes, the coordinator of the owner writes on the registry device what the device reports that differs (`_async_update_device`, see [Placement](#placement)).
- **`parameters`**: dictionary `TapoKasaParameter` → value kept by parameter entities.

### Error translation

`error_translation(err)` (`failures.py`) maps every client exception to the arguments of a translated Home Assistant exception (`translation_domain`, `translation_key`, `translation_placeholders`). It is used by the coordinator, by `async_execute` for every write, by the media source and by the clock. Placeholders never carry anything the device sent or the user typed, only an error code, a method name or minutes.

| Client failure | Translation key | Placeholders |
| --- | --- | --- |
| `TapoKasaLockoutError` | `login_suspended` | `minutes` (rounded up; 30 when the device gives no duration) |
| `TapoKasaAuthError` | `invalid_auth` | |
| `TapoKasaCrossedLoginError` | `login_crossed` | |
| `TapoKasaChildOfflineError` | `child_offline` | |
| `TapoKasaDeviceError` code -64303 | `motor_busy` | |
| code -64304 | `motor_end_stop` | |
| code -64336 | `motor_masked_area` | |
| codes -64302, -64321 | `preset_not_found` | |
| code -64306 | `presets_full` | |
| code -64324 | `privacy_mode_on` | |
| codes -52409, -71114 | `sd_card_missing` | |
| code -71115 | `sd_card_loading` | |
| code 72102 (positive) | `quick_response_unknown` (`QUICK_RESPONSE_UNKNOWN`) | |
| `TapoKasaMethodError` | `unsupported_setting` | |
| `TapoKasaInvalidParamsError` with a method | `invalid_params` | `method` |
| `TapoKasaChildFailureError` with a method | `child_failure` | `method` |
| other `TapoKasaDeviceError` with a method | `method_refused` | `method`, `code` |
| other `TapoKasaDeviceError` | `request_refused` | `code` |
| `TapoKasaOtherDeviceError` (another device answers at the address of the entry) | `unexpected_device` | |
| `TapoKasaStreamBusyError` | `stream_busy` | |
| `TapoKasaStreamLockedError` | `stream_locked` | |
| `TapoKasaNoPictureError` | `stream_no_picture` | |
| any other `TapoKasaConnectionError`, `TapoKasaRefusedError` and `TapoKasaTimeoutError` included | `cannot_connect` | |
| `TapoKasaResponseError` | `invalid_response` | |
| `TapoKasaCompatibilityError` | `third_party_compatibility` | |
| `TapoKasaUnsupportedError` | `unsupported_device` | |
| any other `TapoKasaError` | `request_failed` | |

A child the hub no longer lists fails with `child_removed`. A setup fails with `missing_unique_id` (no unique id to name the device by), `record_unreadable` (see [Record of a hub](#record-of-a-hub)) or `relayed_by_hub` (placeholder `hub`, see [Relayed takeover](#relayed-takeover)). The refusals of a deletion by hand are `remove_root_device`, `remove_listed_root_device`, `remove_paired_device`, `remove_paired_camera` and `remove_listed_camera` (see [Deletion of a device by hand](#deletion-of-a-device-by-hand)). The media service of a device is refused with `media_closed`, `unexpected_device` or `request_failed` (see [Runtime data](#runtime-data)). Other exception keys of `translations/en.json` are raised directly by the module that owns the feature: `camera_account_refused` (clock, camera), `live_video_unavailable` (setup), `camera_setting_unsupported` (camera, and the base entity when the setting is no longer reported right before a write), `camera_removed` and `camera_no_picture` (camera), `number_invalid_chime_duration`, `siren_duration_range`, `siren_volume_zero`, `unknown_tone` (sirens), `summer_mode_active` (climate), `pairing_in_progress` (pair button), `firmware_*` and `update_*` (update), `media_player_*`, `recordings_*` and `service_*`.

### Repairs

`issues.py` creates and deletes the repair issues of the integration, except the two of the ONVIF events (`events.py`, below). Only `detection_sensors_disabled` is fixable (`FIXABLE_ISSUES`, flow below), the text of any other gives the steps. Every issue of `issues.py` carries the entry's `config_entry_id` (hidden while the entry is disabled, deleted by Home Assistant with the entry) and has the id `issue_id(issue, scope)` = `f"{issue}_{scope}"`. The scope (`entry_scope`) is the entry id for the root device and, for a device of a hub, `<entry id>-<the first 16 hexadecimal digits of the SHA-256 of "<entry id>_<device id>">`: Home Assistant adds the ids of the issues to the diagnostics the user shares, so no device identifier is in them. The scope belongs to an entry, not to the product: only the coordinator of the owner of a device raises the memory card issue about it, a move deletes that issue for the entry the device leaves (`async_apply_placement`), and the new owner raises its own at its next refresh. The login issues belong to the login of their entry, whoever owns the device, and stay until it succeeds. The placeholder `name` is the entry title (root) or the device name (child).

No issue tells that a camera device has no entity left, after its hub stopped listing it: the device page says so by itself, and the device may be wanted for later.

| Key (`TapoKasaIssue`) | Severity | Raised | Deleted |
| --- | --- | --- | --- |
| `third_party_compatibility` | error | At setup, at once, when the device turns the login away (`TapoKasaCompatibilityError`) while it is identified again or by the SPAKE2+ login it offers, as a camera that refuses `pake_register` does. A camera that takes the registration and refuses every proof is a refused account instead: the reauthentication starts and its form names the setting. Learn-more link to the README troubleshooting section. | At the next successful setup. |
| `login_scheme` | error | When identifying the device again has failed with `TapoKasaUnsupportedError` at two setup attempts since the last successful setup, counted in memory (a restart starts over). | At the next successful setup. |
| `device_locked` | error | When the device suspends logins (`TapoKasaLockoutError`), at setup or at a refresh, with the placeholder `minutes`. | At the next successful setup or refresh of the root. |
| `device_unreachable` | warning | When the root device has not answered for `_UNREACHABLE_AFTER` (2 hours), counted across setups (`_OUTAGES`): at its refreshes for a mains powered device only, and at failed setups whatever its power source, which is not known before it answers. Not counted while a hub relays for the device, which is then reached. | At the next successful connection or refresh, and when a hub relays for the device. |
| `sd_card` | warning | When a refresh reports a memory card status that is neither healthy (`normal`, `full`, `formatting`, `recording`) nor `offline` (no card), for the root or a camera paired with a hub. The built-in disk of an H500 is reported in the same answer and followed the same way; one text, which names an SD card or built-in storage, suits both. | When a refresh reports a healthy status or no card, and when the device leaves the entry: moved to another one (`async_apply_placement`), or let go by its hub or removed (`async_clear_device_issues`). |
| `detection_sensors_disabled` | warning | At setup, at a refresh that tells another position of a detection and at a change of the entity registry, when at least one sensor qualifies (below). Placeholder `sensors`: the names the user sees, one per line. | When no sensor qualifies any more, and at the setup of an entry without an event manager, except one the user ignored while the entry has the camera account. Not at the unload. |

**Disabled detection sensors** (`disabled_sensors.py`). A sensor of `DETECTIONS` qualifies when all of these hold:

- its description has a `position`, the value its switch sets, which leaves the intrusion and package sensors out;
- its registry entry is disabled by the integration (`RegistryEntryDisabler.INTEGRATION`), never by the user;
- its switch is registered and enabled, and was not disabled since the setup (below);
- the last position read is on. On a camera with several lenses, that is the position of the main lens.

Only an enabled entity has a position read again, and the switch is the only entity every detection has for it, next to the sensitivity of some. Without an enabled switch, the issue could stay once the detection is turned off. This has three consequences:

- a camera added while its new entities stay disabled has no issue until one of these switches is enabled;
- when a switch is enabled, the position known may date back to the setup: the issue waits for the next one, since Home Assistant reloads the entry 30 s later;
- a device the user disabled has no issue, since its switches are disabled with it.

An ignored issue stays ignored while it is only updated, since Home Assistant keeps the ignored version of an issue with its id. Hence what each change does:

| Change | Issue |
| --- | --- |
| A sensor leaves the list and others stay, a sensor is renamed, or one joins without its detection having been seen off | Updated in place, still ignored |
| A detection of the list is read as on after it was read as off | Deleted, then created: shown again |
| No sensor is left | Deleted |
| A refresh fails, or a position is no longer told | Left as it is, with the last known position |
| The entry is unloaded, reloaded, or Home Assistant restarts | Left as it is, then updated by the next setup |
| That setup does not read the position of a sensor the issue lists | The sensor stays listed until its position is read. One the issue does not list never keeps it |
| The same after a restart, which forgets what the issue listed | Left as it is, not shown, until every position is read |
| A hybrid doorbell runs on its battery, without an event manager | Deleted, unless it is ignored: it is then left as it is for the return of the wiring |

Nothing is asked of the camera for it: the follow-up listens to the root coordinator, and returns at once when no position changed, and to `EVENT_ENTITY_REGISTRY_UPDATED`, filtered to the entities created, removed, renamed, enabled or disabled. A detection turned off, then on again outside Home Assistant between two refreshes, or while the entry is not loaded, is not seen.

The fix flow (`repairs.py`) opens on a menu, because the interface of Home Assistant offers no way to ignore a fixable issue:

- `confirm` enables the sensors the dialog listed that the issue still lists and the integration still disables. Home Assistant reloads the entry by itself 30 s after the last one, so the flow does not;
- `ignore` ignores the issue, then ends with `issue_ignored`;
- either one ends with `nothing_to_enable` when the issue or its sensors are gone meanwhile.

The data of the issue hold the registry ids of the sensors, which stay the same when an entity id changes and identify no device. The diagnostics the user shares only hold the id of the issue: Home Assistant leaves the data and the placeholders of an issue that is not persistent out of them.

The two ONVIF issues of `events.py`, of severity warning, are described under [ONVIF events and repairs](#onvif-events-and-repairs): `onvif_unavailable_<entry_id>` (keys `onvif_auth`, `onvif_unsupported`, `onvif_unreachable`, `onvif_failed`, `onvif_closed`) when the detections are not received, and `onvif_shared_<entry_id>` (key `onvif_shared`) when another client takes a part of them. They are independent and may show together.

### Device registry

A product has **one registry device for life**, whichever config entry reaches it: its own entry, a hub that relays for it, a hub that only lists it, or several of these at once. The device keeps its registry id, and with it the area, the name, the labels and the automations of the user, while the entry that owns it changes. Three rules carry this:

1. every party that knows a product looks it up in the registry by the same identifiers, in the devices of every entry;
2. exactly one party decides which entry owns the device, from the state of the config entries, from which of them has the device already, so once its own entry has connected, and, for a camera of the child list whose own entry cannot reach it, from whether the hub reports it within reach;
3. an entity of a value keeps its registry entry when the party that provides the value changes.

Each concern has a module of its own, and none of them reads the runtime data of another entry:

| Module | Concern |
| --- | --- |
| `identity.py` | The keys and identifiers, as pure functions tested alone, without the registries |
| `products.py` | The entries and the registry devices that stand for a product: look-ups only, nothing is written |
| `record.py` | The stored record of a hub |
| `placement.py` | The registry device: created, moved, completed and linked |
| `handover.py` | The registry entities as the device changes hands: parked, claimed, given |
| `sweep.py` | The removal of the entities nothing provides any more |
| `roots.py`, `listing.py` | What the connected entries keep, and what the connected hubs list |
| `hub.py` | The relay, which calls all of these for the devices a hub lists |

#### Identity and keys

| Term | Value | Example |
| --- | --- | --- |
| MAC identifier (`mac_identifier`) | The MAC address in lower case with colons, whatever form the device writes it in | `00:00:5e:00:53:0a` |
| Link identifier (`link_identifier`) | The key of the hub, `_`, the device id under which the hub lists the product; `linked_device_id` is its inverse | `00:00:5e:00:53:01_80AB…` |
| Product key | What the unique ids of the entities of the product start with (`TapoKasaCoordinator.identifier`) | One of the two above |

| Product | Key | Identifiers of its registry device | Connection |
| --- | --- | --- | --- |
| Device with a config entry of its own, hub included | The unique id of the entry, the MAC identifier the config flow gave it (`entry_key`) | (`tapo_kasa`, key), and the link identifier under each hub that has linked it | The MAC address |
| Camera or doorbell a hub lists, in its child list or apart, whose listed MAC address tells it apart | That MAC identifier, so the key its own entry would have | (`tapo_kasa`, key), (`tapo_kasa`, link identifier), and the key of its own entry when that one differs | The MAC address |
| Camera or doorbell a hub lists whose listed MAC address tells nothing apart | The link identifier | (`tapo_kasa`, link identifier), and the key of its own entry if any | None from the hub |
| Sub-GHz device | The link identifier: it is reached through its hub alone, and a MAC address it may report belongs to the radio, not to the network | (`tapo_kasa`, link identifier) | None |

Identifiers are only ever added to a device: a camera two hubs list carries its key and the link identifier of the hub that links it, that of the other hub being added when that one first takes the link, and one paired again under another device id carries both link identifiers.

A camera or a doorbell known by a MAC address also carries, as another MAC identifier, the address its hub lists it with when that one differs from its key (`_async_name_by_address`, at each relay): a hub may start to list another address for a camera it already recorded, which keeps its key, and the camera is then found by that address once it is paired again under an identifier nothing knows. The address of the hub, of another entry (ignored ones included) or of another device names none, nor does one that two devices of the hub share, and a product known by its link identifier alone keeps that only name.

**A MAC address tells a product apart** (`accepted_mac`) when it is six hexadecimal pairs once formatted, is neither `00:00:00:00:00:00` nor `ff:ff:ff:ff:ff:ff`, is not the key of the hub that lists the product, and is not the key of another device id of that hub. Of two device ids the hub lists with one address, the first one keeps it, in the order of the child list, then of the cameras listed apart, and the second one is known by its link identifier (see the last table of this section). The [camera search](#camera-search) and the naming by the listed address are stricter (`unique_macs`): there, an address several device ids share tells none of them apart. The address is that of the list entry of the hub (`TapoKasaDevice.listed_mac`), never the one the identity of the device gives later, so that the key does not depend on which read came first.

**The key of a camera or doorbell never changes once chosen** (`product_key`). The first rule that applies gives it:

1. the key the [record of the hub](#record-of-a-hub) holds for the device id;
2. without a record, the registry devices that carry its link identifier give the key back: the accepted MAC address when it is one of their identifiers, else the link identifier;
3. the accepted MAC address;
4. the link identifier.

Another device id of the same hub may already claim the address. What it is worth then depends on that other id (`TapoKasaHubListing.async_keys`, which takes the child list first, then the cameras listed apart). An id claims the key a coordinator holds it under, the key the record holds for it, the key chosen for it before in the same pass, and every name of the registry device that carries its link identifier, unless that device carries the link identifier of the new id as well:

| The id that claims the key | Meaning | Result for the new id |
| --- | --- | --- |
| Is in the latest list read in full, and so is the new id | Two listings of one address (twins) | The link identifier, unless one registry device carries both: one product then, shown under the other id, and this one waits |
| Is still kept by the client, or only by a coordinator, while one of the two ids at least is in no list read in full: the latest one misses it, or its list came incomplete, was given up or was refused | The product was probably paired again under a new id | It waits, without a key and without entities, until the earlier id is gone or is listed beside it; "Showing %s again once %s drops its earlier listing" (info) |
| Is gone: neither the client nor a coordinator keeps it | The product was paired again | It inherits the key, and with it the registry device and the entities |

#### Record of a hub

The keys chosen by a hub entry are stored in a Home Assistant `Store`, key `tapo_kasa.<entry id>`, version 1 (`_RECORD_VERSION`), one `Store` object per entry and per run (`_hub_record`), so that its writes keep their order across reloads. The file is written only for a hub, and only when the record changed:

```json
{
  "version": 1,
  "minor_version": 1,
  "key": "tapo_kasa.<entry id>",
  "data": {
    "products": {
      "<device id>": {"key": "00:00:5e:00:53:0a", "apart": true}
    },
    "inherited": ["00:00:5e:00:53:0a"]
  }
}
```

| Member | Content |
| --- | --- |
| `products` | One item per camera or doorbell, never a sub-GHz device: its key, and whether the hub lists it apart from its child list. An item is written for each one that has a coordinator and, while a registry device carries its link identifier under this hub, for each one left to another hub and for each one whose link was taken. A camera left to another hub that this hub never linked therefore has no item. An item stays while a registry device carries its link identifier and no other device id took its key, so a camera the hub stopped listing finds its key again when it is listed again. The key of an item that leaves goes to `inherited`, for the next sweep. |
| `inherited` | Keys of the products whose entities the hub still has to sort out: the ones an earlier coordinator, another hub or a removed entry left (see [Entities through a change of provider](#entities-through-a-change-of-provider)). A key the sweep is done with stays in the file for another 190 seconds (`_REGISTRIES_STORED`: `SAVE_DELAY_LONG + SAVE_DELAY` of Home Assistant), the longest Home Assistant takes to store its registries, so that a power cut in between, which brings the entities just removed back, has them removed again. While Home Assistant starts, no key counts as done with, since any later change puts that write off. |

The limit of the second member: any other setup of the entry within these 190 seconds, as after a reload, sweeps the product once more, by what is provided then, so an entity whose value the device gave before and gives no more leaves as well.

- **Reading** (`async_load_record`), before the first refresh of the hub (`_async_setup`). It fails loudly rather than being taken for no record, which would give the cameras other keys: a file Home Assistant cannot read, one of a later version of the record included, raises `ConfigEntryNotReady` (`record_unreadable`) and is left as it is, for a later try.
- **Writing** (`TapoKasaRecord.async_save`): right after the reading, since other entries may have given the hub entities meanwhile and the setup may fail before its first relay; at the end of every relay, which brought the record in line before anything awaited (`_record_products`); and by a sweep that finds the stored keys behind, even before the entry is loaded. What changes while it is written is written next. A write is read back; one that failed leaves the hub working, is logged once as an error ("Could not store which cameras and doorbells %s lists, which is tried again at its next refresh: %s") and is tried again at the next relay. Nothing is written in place of a record that could not be read, nor for an entry removed meanwhile.
- **Removal**: with the entry (`async_remove_record`).

#### Owner of a device

The owner is the config entry the registry device belongs to. A root is owned by its entry. A sub-GHz device is owned by its hub. A camera or a doorbell a hub lists is weighed at each relay (`async_product_entries`):

1. **Claiming entries** (`async_claiming_entries`): the other entries of the integration that stand for the product, in this order: those whose unique id the registry device carries (the link outlives a change of the entry data), those whose stored device identifier (`CONF_DEVICE_ID`) is the id the hub lists, the one whose unique id is the key of the product.
2. **Holder**: the first of them that is not disabled, and no other one is tried in its place. An ignored entry never holds a product.
3. **Owner**: the holder, whatever its state, from the moment it owns the registry device, except under the [relayed takeover](#relayed-takeover); while it owns none, only once it is `LOADED`, as when its device left the registry meanwhile. The hub otherwise. An own entry takes the device itself as it connects (`async_place_root`), so a new entry changes nothing before its first connection, and a disabled entry gives its device to the hub, which gives it back once the entry is enabled and has connected.

| Product | Entry of its own | Owner | Provided by the hub entry | Provided by the own entry |
| --- | --- | --- | --- | --- |
| Camera listed apart (`general`) | None, disabled, or not connected since it was added or enabled | Hub | What the list tells of it (`GENERAL_ENTRY`) | |
| Camera listed apart | Enabled and connected once, whatever its state since | Own entry | The same | Everything the camera answers |
| Camera or doorbell of the child list | None, disabled, or not connected since it was added or enabled | Hub | Everything the camera answers through the hub | |
| Camera or doorbell of the child list | Enabled and connected | Own entry | Nothing but the link: the child list gives no value of a camera | Everything the camera answers |
| Camera or doorbell of the child list | Enabled, unable to reach it | Hub, once it reports the camera within reach, until the own entry connects | Everything the camera answers through the hub | Unavailable until it connects |

No value is ever provided twice: a value that both could provide comes from the owner, and only the values that no direct connection gives (`GENERAL_ENTRY`, what the hub lists of a camera listed apart) come from the hub while the own entry owns the device. The coordinator the hub keeps for a product another entry owns is a **held** coordinator (see [Coordinator](#coordinator)).

#### Relayed takeover

A camera or doorbell of the **child list** (never one listed apart, for which a hub relays nothing) goes to the hub while its own entry cannot reach it. What a relay decides:

| State of the own entry | It owns the device | It does not: the hub does, another hub does, or there is none |
| --- | --- | --- |
| `SETUP_RETRY` or `SETUP_ERROR` (`UNABLE`) | The hub takes it when it reports the camera within reach, else the entry keeps it | It stays with the hub or goes to it, within reach or not |
| `LOADED` | It keeps it | It takes it |
| Any other state, starting included | It keeps it | It stays with the hub or goes to it |

- **The way out.** A root that stops answering while its entry is loaded has its entry reloaded once per failure streak when a hub relays for it ("Reloading %s because a hub relays it"; not for a hub, not while a firmware is installed). The setup fails, the state becomes `SETUP_RETRY`, `SIGNAL_CONFIG_ENTRY_CHANGED` reaches the hub, whose relay takes the device. The setup of the entry raises `relayed_by_hub` ("{hub} relays this device through its own radio link, so it cannot be reached on the network: it is shown through {hub} until it joins the network again") and counts no outage.
- **The way back.** Home Assistant keeps retrying the setup of the entry at its own pace. The setup that connects places the root for its entry, which moves the device back at once, before the platforms are set up; the hub then replaces its full coordinator by a held one.
- **While the hub has not read its lists yet**, as at a start of Home Assistant or a reload of the hub, it relays for nothing, and no entry reads its record in its place. The device stays with the entry that owns it, whichever entry is set up first; an attempt of the own entry that fails before then reports the plain connection error, and the next one `relayed_by_hub`.

#### Placement

`async_place_device(hass, entry_id, *, identifiers, connections, name, info, lookup, **link)` (`placement.py`) is the only function that creates the registry device of a product or places it: its owner, identifiers, connections, information and link. It is idempotent: a placement that changes nothing writes nothing and fires no event. The other writes of the registry are the identity the owner reports (`_async_update_device`, below), the listed address of a camera known by another one (`_async_name_by_address`, see [Identity and keys](#identity-and-keys)), the end of a link or of a sub-GHz device (`_async_let_go_device`, see [Devices a hub no longer lists](#devices-a-hub-no-longer-lists)), and the hand-over at the removal of an entry and the enable of the devices of an entry (`_async_hand_over` and `_async_enable_devices`, see [Setup, unload and removal](#setup-unload-and-removal)).

1. **Look up** the product in the devices of every entry by `identifiers` and `lookup` (`async_product_devices`): the device the entry already owns first, then the one that carries the root identifier of the entry, on which its entities are built, then one that carries an identifier of the product before one that only the lookup finds, then the oldest. The connections are never looked at, since a router integration or another integration for the same product may share the MAC address.
2. **None found**: `async_get_or_create_from_info`, with which Home Assistant matches a device of the entry known the same way, then a device deleted earlier, which comes back with its id, name, area and labels, then an orphan. A product found nowhere is created.
3. **Found**: one write of what differs, through `async_apply_placement`: the owner; the identifiers, united with those it has; the connections, united likewise; `via_device_id`, only when the caller gives it. The name, the model and the versions of a device found are left to the coordinator of its owner.
4. **A device stays with its enabled entry** (`_async_stays`) when it carries the root identifier of the entry that owns it and that identifier is not in `lookup`. Only a hub that weighed that entry puts it in the lookup.
5. **Found more than once**: the first is used, and a warning is logged once per run: "%s has %s devices in Home Assistant, %s keeps the one it owns: the others can be deleted".
6. **A move Home Assistant refuses** (`DeviceCollisionError`: the target entry has another device known the same way) is warned about once, "Could not move %s to %s, which already has a device known the same way: delete the one no longer used", and gives the device of the entry, or the one found as it is.

What the callers give:

| Caller | Identifiers | Connection | Lookup | Name of a new device | Link |
| --- | --- | --- | --- | --- | --- |
| `async_place_root` (the setup of an entry) | The key of the entry | Its MAC address | The link identifiers under which any other entry of the integration may list it (`root_aliases`: the unique id of each other entry, `_`, the device identifier the entry stores) | The title of the entry, with the identity of the device | Never given: only a hub writes it |
| `async_place_child`, hub owner | Key and link identifier | The key when it is a MAC address | The unique id of every claiming entry, disabled ones included | The name the hub lists, with the identity of the device | The root device of the hub |
| `async_place_child`, other owner | The same and the key of the holder | The same | The same | The title of the holder's entry, its identity left to that entry | The root device of the hub |

**When an entry places its root**: once per setup, after the connection. An entry that has not connected yet takes nothing, so the device of a camera a hub feeds stays with that hub until then, and an entry added for a device that never answered has no registry device. A hub places its root the same way, then the children at each relay.

**A change of owner without loss** (`async_apply_placement`). Home Assistant deletes the entities of the entry a device leaves, for which the helpers of the user that follow one delete themselves, and reloads the entry of an entity that the device kept disabled once the device is enabled. It does neither to a registry entity that belongs to no entry. The write is therefore wrapped as follows:

1. the coordinator of the entry the device leaves drops its entities from Home Assistant, not from the registry (`async_drop_device`), which frees their entity ids;
2. the entities are parked (`async_park_entities`), that is given `config_entry_id=None`: those of the entry the device leaves, and those the device keeps disabled, whichever entry they belong to. Only entities of the integration whose entry still exists are; those of an entry being removed go with it. A parked entity still counts among those of its entry (`async_entry_entities`);
3. the device is written;
4. at the next turn of the event loop each entity is given back to its entry, unless it was given to another one meanwhile, and removed when that entry is gone;
5. the memory card issue of the entry the device left is deleted.

**The identity on the device** (`_async_update_device`): only the coordinator of the entry that owns the device writes the model, the versions and the name the product reports, only what differs, and never an empty value: the list of a hub that tells no version, as for a camera listed apart, erases nothing. The name the user gave is a field of its own and always wins on screen. `sw_version`, `hw_version`, `model` and `manufacturer` (`TP-Link`) are the only identity fields written.

#### Link to the hub

`via_device_id` of a camera, a doorbell or a sub-GHz device is the root device of the hub that lists it, whichever entry owns the device. Only that hub writes it, at each relay; an own entry never touches it, so its placements keep the link. It goes when the hub no longer lists the device, and Home Assistant clears it when the root device of the hub is removed. The deletion of the device is refused while the hub, when its entry is loaded, holds it in the latest read of its list, provided that read got the list in full, and as long as the link stands when the entry of the hub is not loaded (see [Deletion of a device by hand](#deletion-of-a-device-by-hand)).

#### Relay of a hub

`_async_relay` (`TapoKasaHubCoordinator`, `hub.py`) brings the coordinators, the registry devices, the link and the record in line with what the client lists and what the other entries hold. It runs within each successful refresh of the hub, and when the products the other entries hold change (`async_follow_entries`). It does nothing while the hub entry is disabled or removed or while its own device has no registry device (`_placing`), since linking a child to nothing would clear its link. Everything from step 1 to step 13 happens within one turn of the event loop, so two relays never meet half made.

1. The products the other entries hold are read (`async_held_products`), and a device the user deleted stops being kept away (`forgotten`) as soon as the latest read of its list got the list in full again.
2. **Keys** of every child, and the children that wait (`TapoKasaHubListing.async_keys`, see [Identity and keys](#identity-and-keys)).
3. **Entries** of each camera and doorbell, which give the owner (see [Owner of a device](#owner-of-a-device)).
4. **Other hubs**: each camera and doorbell whose device is linked to the root of another hub is left to that hub or taken (see [Two hubs that list one camera](#two-hubs-that-list-one-camera)).
5. **Children to add**: those without a coordinator that the latest list read in full holds, or whose list the snapshot does not have, that the user did not delete since, whose registry device no other coordinator of the hub stands for and no other hub still keeps a coordinator for. Two device ids of one product get a single coordinator, the one listed with the MAC address first (`_async_one_each`). Children that no registry device of any entry stands for are limited to `CHILD_ADOPTIONS` (64) per `CHILD_ADOPTION_WINDOW` (1 day, `_async_deferred`); the others wait, with one warning when the wait starts ("Devices %s lists wait to be added, since at most %s devices new to Home Assistant are added within %s hours: they are added as earlier ones get older") and one info line when it ends ("No device %s lists waits to be added any more").
6. **New coordinators** (`_async_adopt`). The client starts the reads of a child the hub owns over (`start_over`), so that nothing its own entry read before, such as the latest ring, counts as an answer. The names of the product under which the entry still holds entities that this coordinator does not provide are left to the sweep (`_async_holds`): any entity counts when the record did not hold the product in the same list, and for a held camera of the child list, whose coordinator provides none; otherwise only those the other list feeds count, which are the three values of a list apart (`APART_MEMBERS`) for a camera of the child list, and any other for one listed apart. A product that moved between the two lists also loses its repair issues.
7. **Coordinators to replace or let go** (`_async_let_go_gone`), each with one info line, for the first cause that applies:

   | Cause | Log | Result |
   | --- | --- | --- |
   | Another hub links the device | "Leaving %s to another hub, which already shows it" | That hub gets the entities |
   | The client no longer keeps the device | "Letting %s go, which %s no longer lists" | See [Devices a hub no longer lists](#devices-a-hub-no-longer-lists) |
   | The owner changed to the hub | "Taking %s back from its own entry, %s lists it" | The device moves at once; a full coordinator |
   | The owner changed to the own entry | "Handing %s to its own entry, %s keeps adding what it lists of it" | The device moves at once; a held coordinator |
   | Same owner, and the client lists the same id as another device, as a camera moving from the list apart to the child list | "Setting %s up again, which %s now lists another way" | Another coordinator, same owner |
   | Same owner, and the registry device left the registry or the coordinator was dropped by a move | "Setting %s up again, whose device left %s meanwhile" | Another coordinator, same owner |

8. The device ids the client dropped that had no coordinator have their devices let go too (`_async_let_go_dropped`).
9. **Placement** of every coordinator left. The devices known by another address then get the one the hub lists (`_async_name_by_address`), and the entities the entry left without a device, as when that device was deleted with another entry, are put back on the device of their product (`_async_attach`). Last come the devices that have no coordinator and whose link was taken, or whose registry device or coordinator went meanwhile while the hub still lists them.
10. What the other entries read is written: `doubles`, then `shown`, the registry devices of the cameras and doorbells that the latest list read in full holds, the ones left to another hub included. It outlives an outage of the hub, and it is what the other hubs and the deletion rules read.
11. The first refresh of the coordinators added for the hub starts in background tasks, except at the first relay of a setup, which the setup reads itself; `SIGNAL_NEW_DEVICE` tells the platforms.
12. A [sweep](#entities-through-a-change-of-provider) is planned for the next turn of the event loop.
13. The **record** is brought in line (`_record_products`).
14. The coordinators let go are shut down (their media sessions are left), the record is written, and the relay runs once more, two turns of the event loop later, when a child whose coordinator it let go is still listed: the replacement comes only once the entities of the first left Home Assistant, since both share their unique ids.

`_async_follow_children` calls it after a refresh, then lets go the registry devices of the hub that nothing stands for (`_async_prune_devices`): those linked to it, and those no longer linked to it that still have entities this entry provided, such as a camera another hub took while this entry was not loaded. That is done once per setup for each list:

- after `CHILD_REMOVAL_LISTS` (3) lists of the cameras listed apart read in full, the cameras the hub listed apart (`_async_listed_apart`: as the record tells, or, for a device the record does not hold, by the entities of the entry on it that a list apart feeds, disabled ones included), whatever the child list;
- after 3 child lists read in full, each while the list of the cameras listed apart, when the hub reads one, was read in full too, was held back after failures or was refused for good, every other device. The cameras listed apart are spared until their own list was read 3 times, so a hub that refuses that list for good never lets them go.

Without a coordinator, a device counts as a sub-GHz one, which leaves the registry, only when the registry knows its unpair button (`async_unpairable`), enabled or not; any other keeps its device, without the link.

#### Two hubs that list one camera

A device has one link. Among the hubs that show a camera, **the one that links it keeps it** (`_async_stand_back`), and the other adds nothing for it: no coordinator, no entity. A hub *shows* a camera when its latest list read in full holds it (`async_shows`); a hub that has not relayed in its current setup shows what it links while it is being set up, unloaded or reloaded, and nothing once its setup failed, its entry is disabled or it is not loaded.

- The second hub notes that it left the camera to the first (`elsewhere` in its [diagnostics](#diagnostics)). The device gets the link identifier under that hub, and the [record](#record-of-a-hub) of that hub an item for the camera, only once it takes the link: until then neither tells of the second hub, unless it had the link before.
- It takes the link at its first relay after the first hub stops showing the camera ("Showing %s, which no other hub shows any more", info): the camera is removed from that hub, or the entry of that hub is disabled, reloaded without success or removed. The change is not immediate when the first hub merely stops answering: its last lists stand. At the removal of the entry of the first hub, the device is [handed over](#hand-over-of-the-devices-of-a-removed-entry) to the second one at once.
- The entities of the first hub's list go to the second one with the device (`async_give_entities`), so the id of an entity both hubs provide survives the change; the sweep of the second one removes the others. That holds as well when the first hub lost the camera while its entry was not loaded, and so had no coordinator left for it.
- A hub never adds a coordinator while another one still keeps one under any name of the product (`async_keeps_coordinator`).

#### Devices a hub no longer lists

The client drops a child after `CHILD_REMOVAL_LISTS` (3) complete lists in a row without it. Its coordinator goes, its entities leave Home Assistant and are left to the next [sweep](#entities-through-a-change-of-provider), its repair issues are deleted, and the device (`_async_let_go_device`):

| Device | Outcome |
| --- | --- |
| Camera or doorbell the hub owns | It stays, without its link, with its registry id, name, area, labels, identifiers and MAC address, and without entities. It can be set up on its own (it keeps the same device then), deleted, or listed again by a hub, which takes it over with its key |
| Camera or doorbell its own entry owns | It only loses its link, and the entities only the hub gave |
| Sub-GHz device | It leaves the registry. Home Assistant keeps what the user set on it while the entry of the hub exists, and for 30 days after that entry is removed: the same device listed again by the same hub under the same device id comes back with it, its registry id included, and so do the devices of a hub added again within those 30 days. Unconfirmed: whether a hub gives a device paired again the device id it had |

#### Entities through a change of provider

The unique id of an entity is `<product key>_<description key>[_<member>]` (`entity_unique_id`). As the key of a product is the same for its own entry and for a hub in nearly every case, an entity keeps its unique id when the owner changes. Four mechanisms of `handover.py` and `sweep.py` carry its registry entry over:

- **Take-over**: the platform of the new provider adds the entity under the same unique id, which Home Assistant matches with the registry entry that was parked or dropped: entity id, name, icon, disable and history stay.
- **Claim** (`async_claim(coordinator, domain, unique_id)`, before each entity is added): when the key differs between the two providers (a hub that knows a camera by its link identifier, whose own entry knows it by its MAC address), the registry entry found under another name the registry device carries (`product_names`) takes the new unique id. The first that applies: one in use under the unique id itself, which needs nothing; one in use under another name; a removed one under the unique id itself, left to Home Assistant, which restores it; a removed one under another name, restored and renamed. A removed one is only taken when its entity id is free, since Home Assistant would otherwise give it another one for good.
- **Gift** (`async_give_entities(hass, key, entry_id, hub_entry)`): the entities an entry has on a product go to a hub with their registry entries, from another hub that stops showing it, or from an entry being removed (`async_inherit`): to a connected hub only at an ordinary removal, and to any enabled hub when `async_end_removals` ends the removal at the next start. The hub is told by `SIGNAL_INHERITED`, and records the key at once, for Home Assistant may restart before its next relay.
- **Sweep** (`async_sweep(root, listing)`): the entities under an *inherited* key that nothing provides any more leave the registry.

A sweep is planned for the next turn of the event loop after a relay, a change of an entry of the integration, a device let go and a gift. It keeps no state of its own: it works from the keys left to sort out (`record.inherited`) and from the coordinators of the moment. Before the entry of the hub is loaded, it only has the keys recorded. Once it is, each key is treated so:

| Product | Entities under its key |
| --- | --- |
| Let go by the hub (`_async_has_let_go`), and another hub shows it or takes it up (`async_showing_hub`) | They go to that hub |
| Let go by the hub otherwise | Those only a list apart feeds leave at once; the others leave too, unless an own entry stands for the product: they then wait for it, since it may take them over |
| Listed, with a coordinator | Those neither provided nor awaited leave, once the entry that owns the device has read it (`settled`). The own entry of a camera listed apart is waited for, disabled or out of reach. So is one whose refreshes fail while the hub has the product in its child list, since the hub takes the device over as soon as it relays it |
| Listed, without a coordinator yet | They wait |

*Awaited* entities are those that a read the device has not answered yet may still bring (`awaited`): the key stays until the client gives that read up. The own entry of a camera keeps the entities only it provides, unavailable while a hub relays for the camera, or disabled with the entry.

**No entity on the device of another entry by accident**: `async_track_entities` adds nothing while the entry unloads, while the device has no registry device, or while the registry device belongs to another entry than the owner the coordinator was created for; an entity being added as its coordinator is let go leaves at the next turn of the event loop.

### Camera search

`discovery.py` runs for the entry of a hub. A hub tells the MAC address of the cameras and doorbells it lists apart (`getGeneralDeviceList`), but no network address, and relays nothing for them: their streams, events and settings need an entry of their own. `TapoKasaCameraSearch` finds these cameras on the network with the datagram described in [Discovery](../protocols/discovery.md) and offers each one through a config flow of the source `integration_discovery`. The same answers offer the other cameras, doorbells, chimes and hubs found.

**What is searched for** (`_async_look`). A *listed camera* is a camera or doorbell that the hub lists apart, whose MAC address tells it apart and is its key, and that no other entry claims (`async_claiming_entries`, ignored entries included). A camera whose every claiming entry is in setup retry under an IP address counts too, since its address may have changed; the attempts and the reload of that entry (`STARTING`) count as setup retry. An entry stored under a host name never does, since the name follows the device. An *unlocated camera* is a listed camera that was not offered in this setup of the hub entry and that no flow of the integration is setting up.

**When it runs.**

| Event | Effect |
| --- | --- |
| Setup of the hub entry | First look; it finds every unlocated camera a gain, and a search follows when there is one. A hub that lists no camera apart, a smart hub included, sends nothing |
| *Gain*: a camera becomes unlocated that the latest look did not list, or listed with an entry that is gone (listed by the hub, its entry in setup retry, its entry or its ignored offer deleted) | Search at once, the turns of the ports start over. During a search, one more is queued |
| Every 15 minutes (`_SEARCH_INTERVAL`) while a camera is unlocated | Search; the timer stops when none is left |
| Stop of Home Assistant, unload of the hub entry | The search is cancelled |

The looks follow the updates of the hub coordinator, `SIGNAL_NEW_DEVICE` of the hub entry and `SIGNAL_CONFIG_ENTRY_CHANGED` for the entries of the integration.

**What is sent** (`client/probe.py`, `async_announcements`). One datagram per address, from one unconnected socket:

| Destination | When | Port |
| --- | --- | --- |
| Each broadcast address the `network` integration gives for the enabled adapters | Every search | 20002, then 20004 at the next search, and so on: 20004 is the only port a sleeping battery camera or doorbell answers on |
| The 253 other hosts of the /24 network of the hub (`sweep_hosts`) | Only when the address of the hub is a private IPv4 address outside every network of the enabled adapters, as with a routed VLAN, which no broadcast reaches. A sweep is due 15 minutes after the latest one when none followed the latest gain, 6 hours after it otherwise (`_SWEEP_INTERVAL`) | Its own turn of the same two ports |

The datagrams leave 50 ms apart (`_SWEEP_SPACING`, 20 per second, about 13 s for a sweep) and the answers are awaited 2 s after the last one. The turns are taken as the datagrams leave and given back when none could be sent. A network that cannot be reached is a warning once per setup of the hub entry ("Could not search the network for the cameras %s lists"), then a debug line; the cause, whose words the system chooses, is only logged at debug level ("The search was not sent: %r").

**What an answer is worth.** Anyone on the network can forge one, so:

- the address used is the source address of the datagram, never the one it announces; it must be a private IPv4 address or one of the networks of the adapters;
- the MAC address, the device type and the model are the only fields read; a model is kept only when it is 1 to 64 letters, digits, spaces, `+`, `/` and `-`;
- a MAC address that answers from two addresses is dropped;
- at most 256 devices that were not asked for are kept per search (`_OTHER_DEVICES`), and at most 32 are offered per setup of the hub entry (`_OTHER_OFFERS`); the listed cameras and the devices of the entries are never counted;
- nothing is stored or sent to the device from the answer: the flow identifies the device again by itself, and the user confirms before any credential is typed. The one exception is an entry in setup retry, which is given the address its device answered from and then logs in there with its stored account, without a question (first row below).

**What is done with it** (`_async_offer`), first rule that applies:

| Answer | Result |
| --- | --- |
| MAC address of an entry in setup retry, from another address than the stored one | A flow that only updates the host, which reloads the entry; "Giving %s the address it answered from" (debug). It waits for the attempt under way, and leaves an entry that is set up by then alone |
| An unlocated camera, with the family of a camera or doorbell (`CAMERA_FAMILIES`) and, when both models are known, the same model up to its first character that is neither a letter nor a digit | Offered under the name the hub gives it, which the flow replaces with the one it has in Home Assistant; "Offering to set up %s, which %s lists, on its own" (debug), with the name on the hub |
| Any other MAC address the hub lists | Dropped: "Ignoring an answer for a device %s lists, which does not match it" for a listed camera of another family or model, "Nothing to offer for an answer of a device %s lists" for one that has an entry, an offer or a flow, or that is not listed apart (debug) |
| Another device of one of the `OFFERED_FAMILIES` (`SMART.IPCAMERA`, `SMART.TAPODOORBELL`, `SMART.TAPOCHIME`, `SMART.TAPOHUB`, `SMART.KASAHUB`), without entry, offer or flow | Offered under its model; "Offering to set up a %s found on the network" (debug), up to the bound above |

A flow carries `host`, `mac` and `name`: the name the hub gives a camera it lists, the announced model of any other device; a device that announced no model, and an entry that only gets another address, have none. Home Assistant starts no second flow with the same data and queues the flows until it has started; the flow sets the MAC address as its unique id, so that it meets the DHCP discovery of the same device and the search of another hub. An offer the user closes without adding or ignoring the device is not made again before the hub stops listing the camera and lists it again, or the hub entry is set up again; an ignored offer is not made again at all.

A battery camera or doorbell asleep answers the datagram on UDP 20004 without waking (C425, C460 and TD21, none of them attached to a hub), but one datagram may stay without answer, and a first answer may take 1 to 2 seconds: such a camera is then found by a later search. Unconfirmed: that the cameras and doorbells a hub lists apart answer the same way while they are attached to it. One on a guest network, or only on the radio or private Wi-Fi network of its hub, is not expected to answer, and the search then keeps running every 15 minutes without a result.

Each search is logged at debug level when it starts ("Searching the network for %s cameras %s lists", the number of unlocated cameras) and when it ends ("%s devices answered the search of the cameras %s lists"), and the first device left out by the bound of the other offers once per setup ("Offering no other device found on the network, since %s were offered since %s was set up"). No address is ever logged.

### Base entity

`entity.py` holds everything platforms share.

**Descriptions bind a query to an entity.** `TapoKasaEntityDescription` (frozen, `kw_only`) adds to `EntityDescription`:

| Field | Meaning |
| --- | --- |
| `query` | The `TapoKasaQuery` whose result holds the value (`CHILD_ENTRY` for a value the hub lists for a sub-GHz device). |
| `path` | Keys leading to the value inside the result; may contain the `MEMBER` marker `"{member}"`. |
| `kinds` | Kinds of device the entity exists for; `None` for all. |
| `component` | Component the device must have for the entity to exist (in addition to the gate of the query). |
| `exists_fn` | Capability test on the snapshot (for example `is_root`, `is_child`, `has_white_lamp`). |
| `value_fn` | Conversion of the raw value (for example `integer`, `whole_number`, `measurement`, `unix_seconds`, decoding of a word). |
| `members_fn` | Members the entity exists for (paired doorbells of a chime, presets, alarm event types…), identifier → name. |
| `available_fn` | Condition under which the device can use the value now (for example `privacy_off` for motor actions, `has_temperature_unit` for a temperature). |
| `unit_fn` | Unit of the value read from the snapshot (`temperature_unit`: the unit a sub-GHz sensor or valve is set to). |

`concerns(info)` tests `kinds`, then `component`; `applies(snapshot)` calls it, then tests `exists_fn`; `reported(snapshot, member)` tells whether the value is still in the snapshot.

`TapoKasaWriteEntityDescription` adds how a value is written:

| Field | Meaning |
| --- | --- |
| `method` | Wire method of the write (`setLensMaskConfig`, `set_led_off`, `set_device_info`…), or a native verb `get`/`set`/`do` when `native`. |
| `write_path` | Where the value goes in the parameters; defaults to the read `path`. |
| `encode_fn` | Conversion of the Home Assistant value to the wire value. |
| `member_key` | Name of the member in the parameters (for example the doorbell MAC address of a chime setting). |
| `native` | The method is a camera dialect native verb (`client` `async_native`). |
| `rewrite` | The write sends back more than the setting. The object the query answers is read again right before; unless `request_fn` is given, the object that holds the setting is then written whole with the change (`catalog.rewrite`), for devices that reset the members left out. |
| `request_fn` | Builds the request from the snapshot, the member and the value, for a write that takes another shape: the motion detection of a hub child, the automatic reboot, the alarm triggers. |
| `refresh` | Read the device after the write (`False` for motor moves, preset recalls, quick responses). |
| `refresh_delay` | Read the device once more after a delay, for settings applied late. |
| `per_lens` | Write for the main lens of a multi-lens camera (`main_lens`): the request carries the section name with the lens suffix. |

`request(value, member, lens)` builds the `(method, params)` pair of a write that carries the setting alone; `write_request(snapshot, value, member, lens)` builds the one of any write. `rewritten(snapshot)` tells which read the write sends back, `None` without one: a number of the alarm section answers the read that reports it, with or without the ranges. `TapoKasaEventEntityDescription` maps the entries of a trigger log to events: `event_map` (entry name → `TapoKasaTriggerEventType`), `event_fn` (an entry whose parameters decide the event, such as a dial rotation or a switch press) and `attributes_fn` (event attributes, such as `degrees`).

**Entities.** `TapoKasaEntity` (`CoordinatorEntity`) sets `_attr_has_entity_name = True`, `device_entry` (the registry device its coordinator placed, whichever entry owns it; no `DeviceInfo`, so adding an entity never creates nor changes a device), `_attr_unique_id = entity_unique_id(coordinator, description, member)` = `"_".join((coordinator.identifier, key[, member]))`, where the first part is the [product key](#identity-and-keys), and for a member the translation placeholders of the member name. It listens to its coordinator with its query as context, so that the coordinator only sends the reads its enabled entities want. A value of `CHILD_ENTRY` comes with the refresh of the hub, so such an entity follows the hub's coordinator (`_lister`). `_handle_coordinator_update` copies the snapshot into `_attr_*` attributes through `_apply`, the single hook a platform overrides; a snapshot without the value leaves the attributes as they are, except for the detection sensors, which stay available without the read of their setting and apply every snapshot. `_offered(options)` drops the options longer than `_LONGEST_OPTION` (255 characters, the longest state Home Assistant keeps) and keeps the first `_most_options` of the others (`_MOST_OPTIONS`, 64), in the device's order; a list cut either way is logged once at debug level (`Options of %s of %s cut, the device sends too many or too long ones`). Every select builds its options through it (`_apply_options`), as do the tones of a siren (`available_tones`) and the tracks of the media player (`source_list`); the time zone select keeps every zone (`_most_options = None`), still without the over-long ones.

**Entity ID changes.** An entity whose entity ID changes stays in place: `TapoKasaEntity.__init_subclass__` defines `async_entity_id_changed` on each subclass, as the inherited one. Until Home Assistant 2027.11, an entity of a custom integration is otherwise removed then added again, unless each class that defines an addition or removal hook (`async_added_to_hass`, `async_will_remove_from_hass`...) or a subclass of it defines that method. A removal would end a playback, a stream, the search of the pair button, the wait of a firmware installation and the end planned for a detection or a siren. What an entity does never depends on its entity ID (the stream a camera has open only keeps the former one as its name in the logs); a class that would need it overrides `async_entity_id_changed`, which the base class then keeps.

**Availability** (`available`): coordinator `last_update_success`, `coordinator.online` (the hub reports the child reachable and the hub answers), the value (and member) still reported by the latest snapshot, and `available_fn` when set.

**Entity creation.** `async_track_entities(entry, async_add_entities, entity_class, descriptions)` builds, for each coordinator of the entry, the entities whose description applies and whose value is reported, keeps listening after each refresh for the others, and watches the coordinators the hub adds later (`SIGNAL_NEW_DEVICE`). A battery camera that sleeps through setup, a doorbell paired to a chime later, a new preset or a sensor paired with a hub while the entry runs therefore gets its entity once the value appears, each exactly once. An entity whose member is a MAC address, such as a doorbell of a chime, has the MAC identifier of it as member. The rules of the [device registry](#device-registry) apply here:

- a held coordinator only gives the entities of the descriptions whose query is one of `_HUB_LISTS` (`CHILD_ENTRY`, `GENERAL_ENTRY`): the owner of the device provides the others;
- nothing is added while the entry unloads, while the coordinator has no registry device, or while that device belongs to another entry than the owner the coordinator was made for; the descriptions left out are looked at again at the next refresh;
- the registry entry of the value is claimed first (`async_claim` of `handover.py`, see [Entities through a change of provider](#entities-through-a-change-of-provider)), and the unique id noted in `provided`; what each platform still waits for is told through `awaited`;
- an entity whose coordinator was let go while Home Assistant added it (`dropped`, or not `kept`) removes itself at the next turn of the event loop (`_async_leave`), its registry entry staying for the next coordinator.

**Writes.** `TapoKasaWriteEntity._async_set(value)` calls `_async_write(description, value, self.member)`, which sends `description.write_request(...)` through `_async_checked`: `device.async_call(method, params)` or `device.async_native(verb, params)`, wrapped by `async_execute`. An entity whose request is not the write of a value (a button, a player) calls `_async_send(request)`. `async_execute` translates a `TapoKasaError` into `HomeAssistantError(**error_translation(err))`, starts reauthentication when the account was refused (`credentials_refused`) and schedules a reload on `TapoKasaUnsupportedError` or `TapoKasaCompatibilityError`, except while the entry is set up. `_async_write` holds `coordinator.write_locks[query]` from the on-demand read of the object of a `rewrite` description (`async_read`) to the end of the write. When that read fails, its error is raised; when the setting is no longer reported, or is found in another read, `camera_setting_unsupported` is raised. Either way nothing is written: the latest refresh never stands in for the read. A child its hub lists out of reach is not read, and its write is refused with `child_offline`. After the write the coordinator refreshes (`async_refresh`), unless `refresh=False`; `refresh_delay` (or `_async_refresh_in`) plans one more read, the latest write deciding when. A write relayed to a child and reported as failed (`_async_checked`) has the device read again at once (through the hub's list for a `CHILD_ENTRY` value); the failure is raised only when the value then does not hold every value written (`_holds`), or already held it before the write; a write the device may have run is never sent again. A move of the motor (the pan and tilt buttons, `motorMove` with `params_fn` `_move`) is a button description, whose `refresh` is `False` by default, so it is not followed by a read; the device layer stops a patrol and retries once when the motor is busy. Nothing is assumed after a write, except for a camera alarm the camera does not report (see the siren platform): the entity shows what the device reports. `async_read(coordinator, query)` reads one query on demand for a write that depends on the latest state (the spotlight toggle, for example).

**Parameter entities.** `TapoKasaParameterEntity` keeps a value in `coordinator.parameters` and sends nothing: `move_step` (pan and tilt buttons), `ring_tone`, `ring_volume`, `ring_duration` (chime `play_chime` button). The value is restored at start (`RestoreEntity` / `RestoreNumber`) and removed when the entity is removed.

**Shared helpers.** `integer`, `whole_number`, `unix_seconds`, `measurement`, `is_child`, `is_root`, `temperature_unit`, `has_temperature_unit`, `valve_states`, `privacy_off`, `has_white_lamp`, `main_lens`, `chime_doorbells` (MAC address of each paired doorbell, as the chime writes it → its position in the pair list, from 1), `secondary_lenses`, `presets`, `reboot_request`, `async_execute`, `async_read` (one query read now through `device.async_read_now`, which keeps its answer, and the snapshot that holds it).

### Platforms

Every platform module declares `PARALLEL_UPDATES` (0 for read-only platforms: `binary_sensor`, `event`, `sensor`, `update`; 1 for platforms that send requests: `button`, `camera`, `climate`, `light`, `media_player`, `number`, `select`, `siren`, `switch`), a description dataclass derived from `TapoKasaEntityDescription`, `TapoKasaWriteEntityDescription` or `TapoKasaEventEntityDescription`, `Final` tuples of descriptions and an `async_setup_entry` that calls `async_track_entities`. The full list of entities with their reads and writes is the [entity map](#entity-map) at the end of this document; this section gives what is specific to each platform.

| Platform | Module | Specific behaviour |
| --- | --- | --- |
| Binary sensor | `binary_sensor.py` | Cameras: one sensor per ONVIF detection (`TapoKasaOnvifDetection`), only when the entry has an event manager. A device gets the sensors of the detections its reads (detection settings) or components report. Each sensor listens to the event manager while enabled; state is on while any source (lens, rule) reports the detection. Line crossing and package events are pulses turned off after 30 s (`off_delay`) unless an end arrives; a state the device only sends again (`resent`) does not turn them on. Vehicle and pet detections, whose end some firmware never sends, are turned off 60 s (`end_timeout`, `_SAFETY_END`) after their latest new detection, which is logged at debug level ("%s reported no end of detection %s, turning it off"); a resent state turns them on only when the property was not detecting yet (`known`), as at a new subscription, since a device that never ends the detection sends it again at each renewal. Unavailable while the subscription does not work, which forgets the detections in progress; available while another client takes a part of the detections. Unknown (`None`) while the detection is read as turned off (`position` of the description), which forgets its detections in progress and hides the ones received, forgotten after the same delays or after 60 s without any (`_SAFETY_END`), and shown if a read tells meanwhile that the detection is on, or while the device cannot be read; never on a camera with several lenses, of which only the settings of the main lens are kept. Hubs and sub-GHz devices: read-only flags of `SMART_INFO`, `SMART_CLOUD` and `CHILD_ENTRY` (motion, contact, moisture, low battery, comfort warnings, valve states). Cameras a hub lists apart: `hub_recording` ("Recording to hub storage", `hub_storage_enabled`), `continuous_recording` ("Continuous recording", `plan_24h_record`) and `backup_wifi` ("Backup Wi-Fi", `wifi_backup_enabled`) from `GENERAL_ENTRY`, diagnostic and disabled by default, each on for a JSON `true` or `"on"`, off for `false` or `"off"`, without state for any other value (`_setting`). The hub provides them on the device of the camera, whichever entry owns that device (`APART_MEMBERS`: key → member of the list entry). |
| Button | `button.py` | `restart` (root only; sent once with `retries=0`, a timeout is taken as the device restarting and the session is reset; `device_reboot` `{"delay": 1}` in the smart dialect, also relayed to a sub-GHz device), `format_sd_card` (root only, available with a card inserted; also deletes the cached recordings of the device, and those of every device paired with a hub whose card is formatted), motor moves (`motorMove` with `move_step` × direction, available with privacy off), `ptz_calibrate`, `play_chime` (chime; tone, volume and duration from the parameter entities, defaulting to the first doorbell's settings), `sync_clock` (`TapoKasaClockButton`: ONVIF for a camera with a camera account, `set_device_time` for a smart hub), `pair` (hub with `child_quick_setup` or `childQuickSetup`: starts a pairing scan, followed in the background, and pairs what it finds; `pairing_in_progress` while one runs), `unpair` (`UNPAIR`; sub-GHz child, disabled by default: makes the hub forget it; the registry tells a sub-GHz device by it). |
| Camera | `camera.py` | With a camera account and a streaming device: `camera` (main entity, HD stream `stream1`), `sd_stream` (disabled), `second_lens` (`stream6`) and `second_lens_sd_stream` (disabled) for dual-lens cameras; `stream_source` gives the `live` address of the [relay](#relay), with the sound, to the WebRTC provider and to any integration that asks, and `async_create_stream` its `segments` address to the stream component, which makes HLS, the recordings and the stills of the stream; neither calls the device. The relay is told the shortest segment of the HLS output, for its lead-in, and 0 for a recording or when that output still holds segments. The stream ends with its entity, whose removal waits `_STREAM_END_WAIT` (5 s) at most for it; the relay then hangs up on every reader (`hang_up`) and refuses the stream until its address is asked for again. Without a camera account (or for a battery or hub child camera): one still-only camera. Stills come from the media session (`coordinator.async_media()`, then `async_snapshot`), fall back on a stream frame, and are shared between concurrent requests; a battery device is asked no more often than it is refreshed, and a failed still is not retried for a minute (`_STILL_RETRY`). A streaming camera waits `_STILL_WAIT` (4 s) for a still of the device, then takes a picture of its stream; the request is given `_PICTURE_WAIT` (9 s) in all, less than the 10 s after which Home Assistant gives up a still with an error that hides the reason; after `_STILL_FAILURES` (3) stills in a row not delivered in time, its stills come from its stream for `_STREAM_STILLS` (1 hour) without asking the device (logged at debug level), after which a single failure more starts that hour again, and a still delivered clears the count. While another device answers at the address of the entry (`displaced`), the camera offers no stream, no stream source and no still, neither from the device nor from its stream; the stream being played is stopped, and a still that was being taken is dropped. A request without a still fails: `unexpected_device` while `displaced`, `camera_removed` once the camera left Home Assistant (`_async_check_still`) or as a still of the device is awaited (`_async_taken`), the trouble of the relay when the stream is in one (`stream_busy`, `stream_no_picture`, `camera_account_refused`, `cannot_connect`), `camera_no_picture` otherwise. An MJPEG view (`handle_async_still_stream`) goes on after a missing still; it ends after 60 s without any (`_VIEW_PATIENCE`), to which a still-only camera adds the time its device is left alone after a failure, at once when the camera leaves Home Assistant and, for a streaming camera, after 15 minutes (`_VIEW_LIMIT`), since some browsers keep the views of closed pages open. Turn on/off writes privacy mode, enable/disable motion detection writes the motion detection switch description. The entity actions are registered on this platform (see [Actions](#actions)). |
| Climate | `climate.py` | `thermostat` (main entity) of a radiator valve: modes heat and off (off is frost protection; summer mode is shown as off and refuses heat with `summer_mode_active`), action from `trv_states`, target step 0.5 from `temp_control` version 2 (`_HALF_STEP_VERSION`), 1 before, target clamped to `min_control_temp` / `max_control_temp`; unavailable without unit or bounds (`_settable`). Target and mode travel in one `set_device_info` when both are given. A failed relayed write reads the hub's list at once. |
| Event | `event.py` | `doorbell` (`TapoKasaRingEvent`, description tuple `RINGS`, event type `ring`) for each doorbell, root or hub child; see [Rings](#rings-and-the-doorbell-event). Trigger log events of sub-GHz devices (`TRIGGER_EVENTS`, `TapoKasaTriggerEvent`): `button` (`single_press`, `double_press`, `rotate_clockwise`, `rotate_counterclockwise` with attribute `degrees`, for every `subg.trigger.button` (S200B and S200D); enabled by default), `motion`, `contact`, `leak`, `comfort`, `press` (disabled by default). Each registers its device with the hub's poller while added. |
| Light | `light.py` | `spotlight` (white lamp on demand: the only request inverts the lamp, so its state is read with `async_read` just before and the request is sent only when needed), `forced_spotlight`, `floodlight` and `night_light` with brightness scaled from the device level range (from a capability read when there is one). |
| Media player | `media_player.py` | `speaker`: plays any media through ffmpeg converted to 8 kHz mono A-law, sent on the talk channel of the media session (`coordinator.async_media()`) after one second of silence; background task of the entry; only `http`/`https` URLs reach ffmpeg; volume is the speaker volume setting. The speaker has a connection of its own, so a recording being downloaded or a still being taken does not hold it back. `play_media` returns once the device accepted the playback (or once the playback was stopped before): a refusal raises its translated error, `media_player_busy` for a code of `MEDIA_BUSY_CODES` (a device that cannot serve the speaker next to its other streams), the translation of the client error otherwise; a failure after the acceptance is logged as a warning ("%s stopped playing on its speaker: %s"), since nobody waits for the playback then. The removal of the entity ends the playback and waits for its ffmpeg, except when the entity goes to another entry or leaves the registry (`async_removed_from_registry`, `coordinator.dropped`): the playback is then cancelled without waiting, since Home Assistant would refuse the entity id to the entity that replaces it meanwhile. `music_player` (baby monitors): play state, track index, volume and repeat mode; tracks from `MUSIC_LIST` offered as sources. |
| Number | `number.py` | Writes the number in the JSON type it was read in. Siren volume and duration have one description per place the alarm settings live (camera hub siren config, smart hub alarm configuration, flat camera alarm config, alert config section with or without ranges), with mutually exclusive `exists_fn`. Chime `doorbell_duration` refuses 1 to 4 s (`number_invalid_chime_duration`). Valve offset and bounds use the valve's unit (`unit_fn`). Parameters `move_step`, `ring_volume`, `ring_duration` restore their value. |
| Select | `select.py` | Options are translated keys for fixed wire values, or names the device gives (presets, siren types, quick responses, chime ringtones, time zones). `preset`, `patrol` and `quick_response` act and show no current option. The nine detection sensitivities (motion, person, vehicle, pet, baby cry, bark, meow, glass break, tamper) have `keep_shown`: picking the option shown writes nothing. `quick_response` has `stale_errors` `quick_response_unknown` (`QUICK_RESPONSE_UNKNOWN` of `failures.py`): a doorbell reached directly that refuses the response picked with `72102` is read again at once (`async_request_refresh`), which brings the responses it has. Alarm mode and sound read the first of `ALARM_SOURCES` that reports them and write with `setAlertConfig` (whole section), `setAlarmConfig` (flat) or a native `set` (oldest firmware). `time_zone` (`TapoKasaTimeZoneSelect`, disabled) writes the zone and its UTC offset. Smart hub `siren_sound`, `siren_volume` and `led_mode` rewrite the whole object read; `temperature_unit` of a climate sensor (`set_temperature_unit`; a refusal is `unsupported_setting`). `ring_tone` is a parameter, kept in the extra restore data of the entity (`option`) and restored from there alone, so that a restart during an outage of the chime, whose state is then unavailable, does not lose it. |
| Sensor | `sensor.py` | Read-only conversions (`_dbm`, `_level`, `_network_name` from Base64, sizes with binary units, Unix instants, coming instants from remaining seconds); values meaning "nothing yet" read as unknown. Signal and SSID sensors share their key across the connection read (root camera, doorbell, camera hub), the identity of a camera hub child, the identity of a smart hub or chime, and the entry of a sub-GHz device. Memory card sensors check the field they show. Temperatures use the unit the device is set to. |
| Siren | `siren.py` | Camera hub siren (`TapoKasaCameraSiren`): `setSirenStatus` on/off; a turn on with tone, volume or duration writes them first with `setSirenConfig` (volume 0 refused with `siren_volume_zero`, duration out of range with `siren_duration_range`, unknown tone with `unknown_tone`). Camera alarm (`TapoKasaCameraSiren` too): `setSirenStatus` with `msg_alarm.status` when the status is reported or the camera is paired with a hub; otherwise, with an assumed state (`_async_follow_order`: a start answered with a `timer` of 1 to 6000 seconds, `_LONGEST_TIMER`, shows the siren on until the timer and `_END_MARGIN` (1 s) have passed, then off; a start without a usable timer shows an unknown state; a stop shows off once a start told its duration, unknown otherwise), the first order of `_ORDERS` the camera takes (`_async_order`): the native `do` order in the forms `manual_alarm` then `manual_msg_alarm`, the status write, then the preview `testUsrDefAudio` of the stored sound. A plain refusal (`_REFUSALS`) moves to the next order, any other failure is raised at once, an order refused as unsupported (`_UNSUPPORTED`) is skipped until the firmware version changes or the entry is reloaded (the entity remembers the refusals in memory), and when every order is refused the first refusal is raised (`unsupported_setting` when none is left to send). Smart hub siren (`TapoKasaSmartSiren`): `play_alarm` with tone, volume (`alarm_volume`) and duration of the call, else the stored settings, else `ALARM_DEFAULT_VOLUME` / `ALARM_DEFAULT_DURATION`; a hub that lists no sound, or stores none it lists, is sent no sound and plays the one it picks; `stop_alarm` to turn off. A read is planned when the alarm duration ends. |
| Switch | `switch.py` | Most settings `on`/`off` written where read; some digits, reversed flags or other paths. Per-lens writes for the main lens; hub children get the motion sensitivity, read again right before, next to the switch and flip through `setRotationStatus`. Members: `alarm_trigger` per alarm event type (whole list read again, then written), `doorbell_ring` per paired doorbell of a chime. Smart dialect: `auto_update` (rewrite of `set_auto_update_info`), `led` (`set_led_off`; for a light switch paired with a hub, read from `CHILD_ENTRY` and disabled by default, a refusal of `set_led_off` as unknown or for its values, `TapoKasaMethodError` or `TapoKasaInvalidParamsError`, has the switch send `set_device_info` `{"led_off": ...}` (`fallback_fn`, `_child_led`) from then on, for the life of the entity, logged at debug level as "%s refused %s, its fallback is sent from now on: %s"), `switch` and `child_lock` (`set_device_info`; a valve that refuses `child_protection` there is sent `set_child_protection`). |
| Update | `update.py` | Camera dialect: latest version from `FIRMWARE_LATEST`, check by the cloud once a day (first 5 min after start), install with `startFirmwareUpgrade`, or with the native `do` `fw_download` when the device refuses it as unknown or for its values, progress polled every 15 s with a 60 s grace period and a 30 min timeout. An installation under way (`coordinator.installing`) keeps the entity available and holds back the reload for a hub that relays for the device. Smart hubs and their sub-GHz devices: offer `SMART_LATEST_FW` daily, download state `SMART_FW_DOWNLOAD` hourly, install with `fw_download` (state then read at every refresh for 30 min). A download state of 3 (downloaded and held until the device installs it and restarts, `_SMART_DOWNLOADED`) shows the update in progress while Home Assistant's installation runs, or for `upgrade_time` plus `reboot_time` plus `_HELD_MARGIN` (1 min) from the first time it is seen; past that, the update is installable again. A device that runs the version offered is done, whatever state it still reports. A wait that ends because the entity is removed, as when the entry reloads for the new firmware a planned refresh read first, succeeds when the device was last read with another firmware and fails with `update_install_interrupted` otherwise; the offered version is cut to `LABEL_LENGTH` (128 characters) like every version a device sends. Chime: offered version and download progress (`CHIME_FW_DOWNLOAD`, every refresh) only, no install. The checks of the devices of one entry take turns; a check asked by the user goes at `WRITE` priority. |

### ONVIF events and repairs

`TapoKasaEventManager(hass, root, factory)` (`events.py`) holds one ONVIF pull-point subscription per entry while at least one binary sensor listens, the manager is started and the device itself answers at the address of the entry. It follows the root coordinator through the `TapoKasaEventRoot` protocol (`config_entry`, `displaced`, `last_update_success`, `async_listen_recovery`, `async_add_listener`), so that it depends on no other module of the coordinators:

- **Subscribe and pull** (`_async_serve`): `async_subscribe(lifetime=120)`, then `async_pull` in a loop; renewal at half the lifetime asked (60 s left, `_RENEW_MARGIN`), or with three quarters of the time granted left (`_RENEW_PART`) when the device grants less than 80 s, so that pulls answered at once, as while a detection lasts, are not each preceded by a renewal, and never with less than a pull that brings nothing and its pause take (22 s); a subscription whose lifetime is spent raises `TapoKasaOnvifSubscriptionError` at once, without traffic. The lifetime is short because a subscription left behind, as by a power cut, takes a slot of the camera and, on some firmware, a part of its messages until it expires. Every pull is followed by a 1 s pause (`_IDLE_PAUSE`), except one that started or ended a detection, so that a device that repeats a detection at every pull while it lasts is asked about once per second. A pull the device closed without answering (`None`) is no failure and does not tell that the events work. After a `TapoKasaConnectionError` of a pull or a renewal, the same subscription is renewed after `_CONNECTION_PAUSE` (5 s), which tells whether the device still serves it, then pulled again. Failures that go on for `_CONNECTION_DELAY` (75 s) without a renewal served in between are raised, and `_UNSERVED_PULLS` (10) of them, those without a renewal served in between counting for one, since the device last ended a pull raise `TapoKasaOnvifSubscriptionError` although the renewals work; each is logged at debug level ("Events of %s not pulled, trying again on the same subscription: %s"). A camera may refuse every connection for a minute beside another client, then serve its subscriptions again; one that restarted no longer serves the subscription, so a new one is created.
- **Outcome of a pull** (`_async_follow`): each pull is timed (`monotonic`). It was *refused* when the device closed it without an answer in less than `_HELD` (2 s), and *held* when it lasted longer, whatever ended it; the others were answered at once. A pull that brought no message and was held for 4 s at least (`_WAITED`), less than the shortest wait asked, *waited*, which shows that the device holds the pulls it does not refuse. The two items below rest on it.
- **Another client** (`_async_follow`, `_async_set_shared`): some devices give each message to one live subscription only, and refuse the pulls of the others or never answer them. `_Contention` (`since`, `signs`, `row`), forgotten when the events stop working, follows the signs of it: `_REFUSALS` (3) refusals in a row, or a `TapoKasaTimeoutError` of a pull or a renewal, once for each pull that waited before, or without such a pull once `_shared` is set, from the end of the lifetime granted at the creation of the subscription on (`since`), since one the entry left behind may live until then. When `_SIGNS` (10) came within `_SIGNS_PERIOD` (900 s), `_shared` is set, a warning is logged ("Events of %s are shared with another client: some detections arrive late or never") and the issue `onvif_shared_<entry_id>` is created. Fewer than `_FEW_SIGNS` (8) within `_SIGNS_PERIOD` clear it ("Events of %s are no longer shared", info level), once signs have counted for as long on the subscription. The sensors stay available: this degraded mode is told by the warning, the issue and the diagnostics.
- **End by silence** (`_async_doubt`, `_async_end_silent`): `_repeats` holds the detections going on, each with the pulls that told it again since one was held or failed, and `_repeated` those the device is known to repeat, from `_REPEATS` (3) on, for the life of the manager. A pull refused or failed, or a subscription replaced at once, puts the detections going on in `_silent`, each with the pulls held since without a word about it. From `_SILENT_PULLS` (5) on, a detection of `_repeated` ends: an update with `detected` false goes to its listeners, logged at debug level ("%s no longer repeats detection %s, whose end was not received"). Meanwhile the pulls ask for `_SILENT_TIMEOUT` (5 s). `_repeats`, `_silent` and the signs of another client are cleared when the events stop working. The rules, their reasons and their limits are in [events](../protocols/events.md#end-by-silence).
- **Clients** (`_async_run`): each failure leaves the subscription to a new client after the delay it calls for, none for the first refused authentication or lost subscription, without cancelling the one given up; each new client reaches the pull points on the ports the previous one used (`announced_ports`). `Unsubscribe` is sent only when the task ends (the manager stopped, the entry unloaded, the last listener gone), within `_STOP_TIMEOUT` (3 s), and by `async_subscribe` before a new subscription of the same client. A task of the entry sends the former (`_async_unsubscribe`), which a second cancellation of the first task, by an unload that another platform holds up, does not give up.
- **Another device at the address**: each listener of a detection also listens to the root coordinator, whose refreshes tell when another device answers (`displaced`). The subscription is then given up without `Unsubscribe`, since that device is sent nothing, its failures and the signs of another client are forgotten and both repair issues are deleted; a new one is made once the device answers again.
- **Dispatch** (`_async_dispatch`): each `TapoKasaOnvifEvent` with a detection key and a boolean state goes to the listeners of its key as a `TapoKasaDetectionUpdate` (`source`, `detected`: the state, false for a `Deleted` property, `resent`, `known`: whether the property was already detecting) through `_async_hand`, which forgets a detection that ended; the first `_NAMES_LIMIT` (32) topics ignored are logged once each at debug level, and as many detections going on are followed at once. `resent` (`_resent`) is true for a message marked `Initialized` that carries no time, or when no synchronization of the subscription is known, or whose time is at most `_RESENT_MARGIN` (5 s) after the reference time: `synchronized` of the client as the creation of the subscription left it or, for a detection going on at the last renewal and not told since (`renewed`), its current value, which each renewal moves, without the 5 s when a held pull brings the message. The messages of a pull are handed over before the events are told to work again; `available` tells the binary sensors whether the subscription works, and the first pull that works after failures is logged at info level ("Events of %s are received again").
- **Failures**: retry delays grow from 10 s to 600 s (`_RETRY_DELAYS`), and the recovery of the root coordinator ends the wait under way and starts them again (`TapoKasaRetry` of `retry.py`); the first failure in a row is logged as a warning ("Events of %s are not received: %s"), the others at debug level; the first refused authentication (token clock offset) or loss of the subscription (`TapoKasaOnvifSubscriptionError`: restart of the device, departure of another client) since a pull was last answered on a subscription at least 30 s old (`_SETTLED`), or since the integration set the clock of the device (`async_set_clock`, during which no subscription is created; a clock left alone does not count), is followed by a new subscription at once, logged at debug level only ("Subscribing to the events of %s again at once: %s"), the sensors staying available; once the failures have lasted 120 s (`_REPAIR_AFTER`), a repair issue `onvif_unavailable_<entry_id>` is created (`async_create_issue`, severity warning, not fixable) with translation key `onvif_auth`, `onvif_unsupported`, `onvif_unreachable` or `onvif_failed` and placeholder `name`. A connection failure met while the root coordinator fails too starts these 120 s again. Closed pulls raise no error: the first one met once the subscription is `_CLOSED_DELAY` (300 s) old, none having been answered since the setup or the last failure, is reported once per subscription by `_async_report_closed`, which logs the same warning (`_async_report`, shared with the failures), creates the same issue with the translation key `onvif_closed` (`_CLOSED_ISSUE`) and starts the 120 s again; the subscription goes on, pulled as before. The issue is deleted on success. This issue and `onvif_shared_<entry_id>` (same helper, `_async_create_issue`, same severity and placeholder) are both deleted when the last listener leaves, while another device answers at the address, when the entry has no camera account and when the entry is removed. An unload only deletes the second one, since the user may have ignored the first.
- **Credentials**: `stream_credentials(entry.data)` returns the camera account as `TapoKasaCredentials`; `onvif_factory(hass, data, info)` returns, from the data of the entry, a client factory only for a streaming device with a camera account.

### Hub event poller

`TapoKasaHubEvents(hass, entry, hub)` (`hub_events.py`) reads the trigger logs of the sub-GHz devices of a hub for the event entities, which `register(child_id, listener)` while added; a device with no registered entity costs no read. It runs as a timer plus a background task of the entry from `async_start` to `async_stop`.

- **Cycles**: each cycle reads one page (`EVENT_PAGE_SIZE` 10 entries) of every registered device in one query of `EVENT` priority (`device.async_trigger_logs`), several devices in one batch of the hub while the hub accepts it (`batching`). The next cycle starts after three times the length of the last one (`_CYCLE_FACTOR`), within `EVENT_MIN_DELAY` (1 s) and `EVENT_MAX_DELAY` (5 s); a failed cycle doubles the pause up to `EVENT_FAILURE_DELAY` (30 s). `delay` and `last_cycle` are exposed for the diagnostics.
- **Refusals**: a hub that refuses the parameters of a page of 10 (`TapoKasaInvalidParamsError`, for any of its devices) is asked pages of `_SMALL_PAGE` (5) for all of them for `_SMALL_PAGE_PERIOD` (1 hour), with one warning. A device whose page is refused otherwise waits a pause that starts at 2 s and doubles up to 30 s (a warning at the second refusal in a row only); a page is set aside while the hub lists the device out of reach.
- **Pacing**: when the hub takes one request per child, devices without a button are read every `_UNBATCHED_INTERVAL` (15 s); a button of a camera hub whose log is empty is read every `_EMPTY_INTERVAL` (30 s) after `_EMPTY_READS` (10) empty reads, until an entry appears.
- **Tracking**: each device has a `TapoKasaTriggerTracker` (`armed(child_id)` tells whether it armed); the pages back it asks for are read in the following cycles, at most `EVENT_MAX_ENTRIES` (50) entries gathered.
- **Hub clock** (`hub_time`): the hub's time is its last reported time (`SMART_TIME`, or the clock status of a camera hub) plus the time elapsed since. Entries are fired only when not older than `EVENT_STALE_SECONDS` (120 s) by that clock; entries of a hub whose time is unknown are fired whatever their age. When a new entry looks stale and the time was reported more than `_CLOCK_TRUSTED` (60 s) ago, the hub's time is read again first (`async_read_now`).
- **Logging**: a failing cycle is logged at debug level, then as a warning after `_FAILURES_LOGGED` (2) failures in a row, and the recovery at info level.

### Rings and the doorbell event

`rings.py` keeps one process-wide `TapoKasaRingListener` under the `_RINGS` `HassKey`, stopped on `EVENT_HOMEASSISTANT_STOP`. `async_start_rings(hass, entry)` registers the host of the root device while the entry has a doorbell coordinator (`_doorbells`: the doorbell itself or a doorbell paired with the hub that the hub owns; a doorbell the hub lists apart, which the hub relays nothing to, does not count, and neither does one another entry owns, whose held coordinator reads nothing), and follows `SIGNAL_NEW_DEVICE` of the entry: the registration is made when the first doorbell comes and withdrawn when the last one leaves or the entry unloads. A datagram sends the dispatcher signal `ring_signal(coordinator)` (`tapo_kasa_ring_<scope>`, the [scope](#repairs) of the coordinator) at once only when the device is or pairs a single doorbell (`_paired`, which counts the doorbells another entry holds too) and the entry holds it. Otherwise, since the datagram does not tell which one rang, the doorbells the entry holds are read (`_async_attribute`, in a background task of the entry): one after the other, since they share the connection of their hub, each with `async_refresh` of its coordinator, which starts at once even within the cooldown of a refresh asked for just before and reads a camera behind a hub at once; the doorbell whose last alarm reports a new ring fires it, so that the ring of a doorbell another entry holds fires none of them. One read runs at a time per entry (`_async_read`); the datagrams that come during it have the doorbells read once more when it ends (`pending`). A ring entity that fires the ring its last alarm reports tells it back by `ring_fired_signal(coordinator)` (`tapo_kasa_ring_fired_<scope>`), and `async_receive_rings` notes in `receivers` the doorbells whose ring entity receives their rings. When none fired, every doorbell the device is or pairs is held by the entry, each was read by a refresh that succeeded and each has a ring entity receiving its rings, the ring is lost: a warning is logged once per registration of the entry ("Ring announced by %s is lost: none of its doorbells (%s) reports it as its last alarm", with names and models); when a read failed, the hub still fails or a doorbell has no ring entity, as when the user disabled it, it is only logged at debug level (`_log_unfired`) ("Ring announced by %s not found: %s could not report it"). A hub whose failed refreshes left its doorbells unavailable is read before them, since they stay so until it answers; the ring that read fires is noted as well. A datagram received while the entry is not loaded, or once its last doorbell left, is dropped. A port that cannot be bound, or an address that cannot be resolved, does not fail the setup: the first entry that fails logs a warning, which is not repeated while an entry fails (`_failing`, "Doorbell rings cannot be received on UDP port %s, they may come late or be missed"), and the entry tries again every `_RETRY_DELAY` (30 s) (`_async_plan`), or at the next change of its devices when that comes first, which cancels the planned attempt. A lost socket plans an attempt the same way (`_async_lost`). Once no entry fails any more, the registration that succeeded last logs it at info level ("Doorbell rings are received again on UDP port %s"). Meanwhile a ring is only learned from the last alarm its doorbell reports at a refresh, and is missed when another alarm followed it before that refresh.

The registrations are kept by entry id under the `_REGISTRATIONS` `HassKey`, from the start of the service to the unload of the entry (`async_make_known`). `rings_announced(hass, coordinator)` tells from them whether an announcement rings the doorbell of a coordinator at once: the host of its entry is registered, and the device is or pairs no other doorbell (`_sole_doorbell`, the rule the dispatch follows). The signal `tapo_kasa_ring_registration_<entry id>` tells the ring entities of the entry that the answer may have changed, when a registration is made, lost or withdrawn, and when a device comes, leaves or is dropped by the client: they apply the latest snapshot again, which fires a ring that waited, and write their state.

The `doorbell` event entity (`TapoKasaRingEvent`) is available while its device is, like any entity, and also while `rings_announced` holds for it, its hub does not list it out of reach and no other device took its address: automations ignore what an unavailable entity becomes, and the announcements do not depend on the readings. A new last alarm read while the entity is unavailable, as when a paired doorbell answers before its hub does, is left for the next time the entity is told of a snapshot. The state is written before any ring is fired (`_fire`), so that the ring never is the change that ends the unavailability.

The entity fires `ring` on the signal, and on a change of the last alarm reported by `LAST_ALARM` (`system.last_alarm_info`) whose alarm type is `ring` or `doorbell` in any case (`_RING_ALARM_TYPES`). `last_alarm_time` is read by `_seconds`: an empty text or 0 is no alarm yet, which is no ring whatever its type, and a negative time or one past `LATEST_TIMESTAMP` (253402300799, the last second of year 9999) is unreadable, which changes nothing. The first last alarm known is history; any other time, an earlier one included (a camera kept off the internet sets its clock back after a power cut), is a new alarm. The first change of the last alarm after an announced ring is that ring or an alarm that followed it, and fires nothing; an announcement within `_SAME_RING` (`RING_DEBOUNCE`, 2 s) after a ring learned from the last alarm is that same ring. Each ring carries the attribute `alarm_time` (`ATTR_ALARM_TIME`): the time the datagram arrived for an announced ring, the `last_alarm_time` of the device for a ring learned from the last alarm, however old, as a UTC ISO 8601 text to the second (`isoformat(timespec="seconds")`). Unconfirmed: which of `ring` and `doorbell` each firmware reports as the alarm type of a ring, and how soon after the datagram a doorbell behind a hub reports the ring in its last alarm.

### Actions

`services.py` registers three entity services on the camera platform with `async_register_batched_platform_entity_service`, so a call targeting several entities of one device sends one request per device (`_async_carry_out`). Schemas are probatio; `services.yaml` declares the fields (object selectors with translation key `record_range`, a select with translation key `record_mode`); `icons.json` has an icon per service.

| Service | Fields | Request | Validation keys |
| --- | --- | --- | --- |
| `save_preset` | `name` | `addMotorPostion` with `{"preset": {"set_preset": {"name": ..., "save_ptz": "1"}}}` | `service_presets_unsupported`, `service_preset_name_digits` (a name of digits only would be taken for an identifier) |
| `delete_preset` | `preset` (name or identifier) | `deletePreset` with `{"preset": {"remove_preset": {"id": [...]}}}` | `service_presets_unsupported`, `service_preset_unknown`, `service_preset_ambiguous` |
| `set_record_plan` | `enabled`, `monday` … `sunday` (time ranges with a mode) | `setRecordPlan` with `record_plan.chn1_channel`: `enabled` and one JSON list per day of `"HHMM-HHMM:mode"` (`continuous` 1, `motion` 2) | `service_record_plan_unsupported`, `service_record_range_minutes`, `service_record_range_order`, `service_record_range_overlap` |

Each call refreshes the coordinator after the write; device refusals go through `async_execute`.

### Diagnostics

`diagnostics.py` returns the entry (data and options redacted), how its setup stands (`setup`, below), how the ONVIF events fare when the entry has an event manager (`events`, below), the state of the live video when the entry has a [relay](#relay) (`live_video`, below), and one block per device (`devices`):

- `info`: model, kind, category, family, hardware and firmware versions, battery power, child flag, lenses and negotiated components;
- `coordinator`: `online`, `last_update_success`, `last_exception` (the class name of the client error only), consecutive `failures` and `update_interval`;
- `backoff`: per held read, its refusals in a row and `retry_in` (rounded seconds);
- for a hub (`TapoKasaHubCoordinator`), `hub`: the child list state (`child_list`, a `TapoKasaListState`), the state of the list of cameras listed apart (`general_list`, `None` for a hub without `generalCameraManage`, otherwise the members of a `TapoKasaListState` plus `refused`, the value of `general_refused`; the list is not complete while its read fails, whose hold `backoff` then shows under `general_cameras`, nor once the hub refused it for good, `refused` being then true with no `general_cameras` in `backoff`), the skipped entries of the latest lists read in full (`skipped`, only their category, model and device model: the entries of a category or family the integration leaves to the hub, those without a usable identifier, and those of the devices whose latest entry was skipped as malformed, `malformed` above 0), each device the hub lists (`paired`, below) and the trigger log poller (`trigger_poller`: `delay`, `last_cycle`, `batching`) and the [camera search](#camera-search) (`camera_search`, below);
- for a device of a hub, `pairing`: see the table below; for the device reached directly, `hub_link`, whether its registry device is linked to a hub that lists it (`None` for a device of a hub);
- `snapshot`: every read result, masked.

| Member | Content |
| --- | --- |
| `setup` | `state` (state of the config entry in Home Assistant, such as `loaded`, `setup_retry` or `setup_error`), `failure` (translation key of the failure of the setup, such as `cannot_connect`; `None` without one, and for an error the integration did not foresee, which leaves the entry in `setup_error` and is in the log) and `placeholders` (those of the failure: `code`, `method` and `minutes` as they are, `_SHOWN_PLACEHOLDERS`, any other one masked, since it may hold a name, an address or the text of an error). The text of the failure is left out |
| `events` | `TapoKasaEventState` of the event manager, counted since the setup of the entry: `available` (the events work: a pull succeeded, and no subscription was lost since but one replaced at once), `failures` (failures in a row, the report of closed pulls included), `answered` (pulls the device answered, even without a message), `messages` (messages received), `refusals` (pulls refused), `unanswered` (pulls and renewals the device never answered), `signs` (signs of another client met within the last 15 minutes, up to the 10 that report it, kept by a subscription replaced at once and forgotten when the events stop working), `shared` (another client is reported), `repeated` (kinds of the detections the device is known to repeat while they last), `silent_ends` (detections ended because the device no longer repeated them). Never the source of a detection, which names the lenses and the rules, nor a time. Absent without a camera account |
| `live_video` | One item per stream played since the setup, under its path (`stream1`): `readers` (readers now), `sessions` (sessions opened with the device since the setup; a number that grows while somebody watches tells of a video that is cut), `codecs` (codec of each track), `trouble` (class name of the error the stream is in, or `None`). Never the local address, its key nor its port |
| `paired[]` | One item per device the hub lists, without any identifier, `elsewhere`, `waiting` and `shown` being read from its `TapoKasaHubListing`: `model`, `kind`, `general` (listed apart), `held` (another entry owns its registry device), `elsewhere` (left to another hub, which shows it), `waiting` (an earlier listing of the product has to go first), `shown` (the latest relay read its list in full and holds it; `None` for a sub-GHz device), `found_on_network` (the search offered it in this setup of the hub entry, and no entry has it since) |
| `pairing` | `entry` (the entry the hub lists, masked), `general`, `armed` (its trigger tracker armed), `held`, `key` (`address`: the product is known by its MAC address; `scoped`: by its link identifier), `linked` (its registry device is linked to a hub) |
| `camera_search` | `waiting` (cameras still searched for), `found` (listed cameras offered in this setup), `others` (other devices offered), `last_search` (UTC ISO 8601, `None` before the first), `swept` (the latest search swept the network of the hub) |

The file exists for an entry that is not loaded too. The setup gives an entry its `runtime_data` once the device is connected and before its first refresh, and Home Assistant takes them back when a loaded entry unloads, so that `devices` depends on how far the setups went:

| Entry | `setup` | `devices` |
| --- | --- | --- |
| Loaded | `loaded`, no failure | One block per device |
| No setup got to read the device since Home Assistant started, or since the entry was loaded and then unloaded: device out of reach, account or login scheme refused, other device at the address, local port of the live video refused | `setup_retry` or `setup_error`, with the failure | `None`, and neither `events` nor `live_video` |
| A setup failed while it read the device: first refresh refused, for example | `setup_retry` or `setup_error`, with the failure of the latest setup | The blocks as the latest setup that read the device left them, the refused reads and the last error included, even when a later setup did not reach the device |
| Loaded, then unloaded or disabled | `not_loaded`, no failure | `None` |

What the `events` block tells about detections a user reports as missing, late or stuck: `available` false with `failures` above 0, the detections are not received (the log gives the reason, and so does the repair issue when there is one); `answered` at 0 with `available` false, the device has served no pull yet: it closes each one at once if `refusals` grows from one download to the next, after a wait if neither `refusals` nor `unanswered` does; `messages` at 0 for days, the device detects nothing or sends nothing; `signs` near 10 or `shared` true, another client takes a part of the detections; `signs` below 8, a few answers the network lost, another client that has just come or left, or one that shows little; `refusals` or `unanswered` above 0 with `signs` at 0, a connection the network cut, a device that closes every idle pull at once, a subscription the entry left behind itself, another one gone since, or events that no longer work (`available` false); `silent_ends` above 0, ends that were not received, for the kinds of `repeated` only.

What the `hub` block tells about a camera a user reports as missing: `elsewhere` true, another hub shows it; `waiting` true, the hub lists the product twice and the earlier listing has not gone yet; `held` true, look at the entry of the camera; `shown` false, its list was not read in full (see `child_list`, `general_list` and `backoff`).

`TO_REDACT` covers the host, both accounts, discovery keys, title and unique id, the connections and the identifiers of registry devices; names given by the user (`alias`, `chn_alias`, `chn_name`, `dev_name`, `device_alias`, `device_name`, `display_name`, `name`, `nickname`); device, hardware, firmware and OEM identifiers (`dev_id`, `device_id`, which also masks the identifier of its device the entry keeps in its data, and `matter_controller_leader_dev_id`, which holds the hub's own `dev_id` when it leads the Matter controllers of the home), parent and original device identifiers, the temperature sensor a valve uses, bar code, setup code and payload, event identifiers; MAC, IP, gateway, netmask, radio addresses (`ext_addr`, `short_addr`, `subg_phyid`) and MAC lists; SSID and BSSID (`ssid`, `bssid`, `connect_ssid`, `current_ssid`, and `backup_wifi` of a camera listed apart); the bound account, e-mail, owner, nonces, keys, `stok` and tokens; onboarding times; latitude, longitude, location, region, time zone, zone id, local time, UTC offset (`time_diff`) and every `start` / `end` / `start_time` / `end_time` (daylight saving rule, LED night period). `_mask_address_names` replaces object member names that are MAC addresses (a chime keys its doorbell settings by MAC) by `**REDACTED**_<rank>`, so the structure stays readable without the address.

### Clock synchronisation

`clock.py`: with the `time_sync` option, `async_start_clock` checks the device clock at setup, every hour (`_async_keep_clock`, 3600 s) and each time the root coordinator recovers from an outage (`async_listen_recovery`), as a background task of the entry that ends with its unload. The clock is read, then set only when it is more than 5 s off (`_TOLERANCE`) or not told: a setting makes some cameras stop applying daylight saving time until they restart (see [Setting the clock](../devices/cameras/system.md#setting-the-clock)). A right clock reads up to 2 s late, which the tolerance leaves room for, and an error of 5 s hardly shows in the dates of the events and recordings. A SMART hub, whose clock is read before each setting as well, follows the same rule. A failed setting is tried again after 60 s, doubling up to 3600 s (`_RETRY_DELAYS`), through the same `TapoKasaRetry` as the events. A camera takes Home Assistant UTC time through ONVIF `SetSystemDateAndTime` (time zone and DST flag untouched), under the camera account; an entry of a camera without it cannot have its clock set, which is logged once. A smart hub takes Unix seconds through its control channel (`set_clock`: `set_device_time` with `time_diff` and `region` sent back as `SMART_TIME` answers them right before, or left out for a hub that never answered it or refused it until the read was given up), with no other account. A chime's clock is only read (`CHIME_TIME`). A turn is skipped while another device answers at the address of the entry (`displaced`), which counts as a failure. A failure is logged as a warning after a success, then at debug level while it lasts. The `sync_clock` buttons call the same helpers without a tolerance, whatever the option says, and always set the clock; refused ONVIF credentials raise `camera_account_refused`, since the camera account, not the TP-Link account, is at fault.

### Media source and recording view

`media_source.py` exposes the recordings of the memory cards in the media browser (`TapoKasaMediaSource`, name "Tapo / Kasa"). `async_get_media_source` also registers the view. Identifiers are `entry_id[/device_registry_id[/YYYYMMDD[/start/end]]]`, or `entry_id/device_registry_id/-YYYYMMDD` for the days up to one, matched by `_IDENTIFIER`; no device identifier or address ever appears in them.

| Level | Content |
| --- | --- |
| Root | Loaded entries that own a device with recordings (`recording_device`: lensed, `playback` component, registry device owned by the entry). |
| Entry | Days of the root device, or the hub's children that record, those with an entry of their own left out. |
| Device | Days with recordings up to the device's today, newest first (`TapoKasaRecordingView.async_days`): all of them for a device reached directly, the newest part for a hub child. |
| Older days | Last folder of the days of a hub child while some are left to search: the same list up to an earlier day. |
| Day | Recordings, newest first, titled by local start and end time, with a thumbnail URL for detection recordings (`has_thumbnail`: not continuous type 1). |

`async_resolve_media` returns the view URL of the MP4 file; a recording that may still be written is refused as `recordings_in_progress`. A recording is in progress (`_recording_in_progress`, `async_in_progress`) when its end, read on the device clock and moved back by the offset of that clock, is less than 60 s (`_RECORDING_MARGIN`) before the time of Home Assistant: the device lists a recording before it closes it. The offset is the device clock (`getClockStatus`, `CLOCK`, `system.clock_status.seconds_from_1970`, read with `async_read_now`) minus the clock of Home Assistant, kept `_OFFSET_LIFETIME` (300 s) per device, then read again at once; a device whose clock cannot be read gets an offset of 0, logged once per entry at debug level ("Clock of %s not read (%s), its recordings are judged by the clock of Home Assistant"), and so does one whose address another device took, whose clock is never read. The ONVIF clock offset is not used. Browse errors are `recordings_invalid_identifier`, `recordings_unavailable`, `recordings_none`, `recordings_none_found` and `recordings_none_older` for a hub child, `recordings_unknown`, `recordings_unsupported`, or the translated error of the client or of the media service (`unexpected_device`, `media_closed`, `request_failed`).

`TapoKasaRecordingView` (`media_view.py`, `requires_auth = True`, name `api:tapo_kasa:recordings`) serves `/api/tapo_kasa/recordings/{entry_id}/{device_id}/{day}/{start}/{end}.{mp4|jpg}`. Patterns are strict (`[0-9A-Za-z]{1,64}`, `[0-9a-f]{32}`, 8 digits, 1 to 10 digits); the entry must be loaded and the device registered to it with recordings (`locate_device`). A camera with an entry of its own, which owns its registry device, is served and browsed under that entry alone, never under the hub that also lists it (`recording_device`). Status codes: 404 for unknown identifiers and for a recording erased while its file was produced, 409 for a recording that may still be written and is not cached (a cached file is served without that check), 502 for a device failure, 503 for a thumbnail asked while the device is busy, for an entry that unloads or lets the device go meanwhile and for an entry at whose address another device answers, 500 for a failed conversion.

- **Turns**: a device sends recordings only of the day searched last and serves few playback sessions at a time, and the integration keeps one shared media connection per device (`_DeviceState`), so listings, downloads and thumbnails of a device take turns (the speaker plays on a connection of its own); a thumbnail never delays a listing or a download (refused with 503 instead); the listing of a day is reused for 60 s (`_LISTING_LIFETIME`).
- **Conversion**: `async_download` streams the MPEG-TS; video is spooled to `video.ts`, G.711 audio extracted by `TapoKasaAudioExtractor` to `audio.g711` (8 or 16 kHz from the microphone sampling rate, else by codec); the ffmpeg binary that Home Assistant provides (its `ffmpeg` component) remuxes them (video copied, audio to AAC, `faststart`) within 600 s; at most 2 GiB downloaded.
- **Cache**: files in the Home Assistant cache folder per entry, written atomically, served with range support; after each addition, items unused for 3 days and then the least recently used beyond 1 GiB are deleted. The folder of an entry is deleted with the entry (`async_remove_recordings`). A format of the memory card deletes the files of the device, whichever entry produced them (`async_erase_recordings`): they are named after the registry id of the device, which stays the same when the device goes from a hub to its own entry. The format of the card of a hub deletes those of every device paired with it as well.
- **Lifetime**: production runs as a background task of the entry, cancelled with the request or the entry unload; file operations run in the executor.

### Translations, icons and quality scale

`translations/en.json` holds every user-visible text in English: config flow steps, errors, aborts and progress, options, entity names (per platform, including member placeholders), entity state names and event types, exceptions, repair issues, services and selectors. Each text is written in full, since nothing resolves a reference to another one in a custom integration. The 27 language files are kept in step. `icons.json` gives an icon per entity translation key (with state icons where states differ) and per service. `quality_scale.yaml` lists every rule as done except `docs-conditions` and `docs-triggers`, exempt because the integration provides no conditions or triggers.

## Data flows

### Refresh to entity state

```text
coordinator timer (5 s hub with sub-GHz devices, 30 s, or 600 s battery / sub-GHz)
  └─ TapoKasaCoordinator._async_update_data
       └─ TapoKasaDevice.async_refresh(wanted)              client/device.py
            ├─ plan: catalogue reads that apply and are wanted, minus reads held back or not due
            ├─ TapoKasaProtocol.async_query (gate, batched, relayed through
            │    the hub for a child)                        client/protocol.py
            ├─ transport.async_send (KLAP / AES / passthrough / TPAP)
            ├─ _normalise: drop members starting with ".", collapse per-lens sections
            ├─ hub: child list pages → children added, updated, removed
            └─ TapoKasaSnapshot(info, values{query.key: result})
       ├─ repair issues followed (memory card, lockout, reachability)
       ├─ device registry update if the identity changed (owner of the device)
       └─ root of a hub: TapoKasaHubCoordinator._async_relay
            ├─ keys, owner of each camera and doorbell, other hubs
            ├─ child coordinators created (full or held) or shut down, SIGNAL_NEW_DEVICE
            ├─ registry devices placed, linked to the hub, let go
            ├─ record of the hub written when it changed
            └─ async_sweep at the next turn of the event loop
  └─ listeners: async_track_entities (new entities when a value appears)
               TapoKasaEntity._handle_coordinator_update
                 └─ _apply: description.value(snapshot, member) → _attr_*
```

A refused read is held back by the client (30 s × consecutive failures) and given up after 10 failures, then tried again hourly to daily; the corresponding entity is never created, or becomes unavailable because its value is no longer reported. A failed refresh (beyond a first transient failure) marks the entities of the device unavailable (and those of the hub's children, through `online`), except those that do not depend on the refreshes: the detection sensors while their subscription works, the firmware entity while an installation runs, and the `doorbell` event while an announcement rings it at once (see [Rings and the doorbell event](#rings-and-the-doorbell-event)).

### Entity action to device request

```text
service call (switch.turn_on, select.select_option, number.set_value, climate.set_temperature, ...)
  └─ platform entity method
       └─ TapoKasaWriteEntity._async_set(value)
            └─ description.request(value, self.member, main_lens) → (method, params)
            └─ _async_send
                 ├─ async_execute(device.async_call(method, params))
                 │     or device.async_native(verb, params)
                 │   client: WRITE priority, offline child guard, motor busy →
                 │   STOP_PATROL and retry, refusal → TapoKasaDeviceError subclass
                 │   failure → HomeAssistantError(error_translation)
                 │            + reauth (account refused) / reload (scheme, compatibility)
                 ├─ relayed failure: read again, raise only if the value does not hold
                 ├─ coordinator.async_refresh()   (unless refresh=False)
                 └─ planned read after refresh_delay (if any)
```

Writes that send back more than they change (whole alarm section, record plan, reboot schedule, alarm trigger list, motion detection of a hub child, smart hub alarm, LED, automatic update and clock settings) are built from an on-demand read made right before, never from the latest refresh; the spotlight toggle reads its state with `async_read` first as well. Parameter entities stop at `coordinator.parameters` and send nothing.

### Other flows

| Flow | Path |
| --- | --- |
| Detection | Device → ONVIF `PullMessages` → `TapoKasaEventManager` → listeners per detection key → binary sensor state. |
| Sub-GHz state | Smart or camera hub refresh (5 s) → child list page → `CHILD_ENTRY` of each child → child coordinator → entities. |
| Camera a hub lists apart | Camera hub refresh → `getGeneralDeviceList` → `GENERAL_ENTRY` of each child → child coordinator, held when the camera has an entry of its own → its entities on the one device of the camera, next to those of its own entry. |
| Change of owner | `SIGNAL_CONFIG_ENTRY_CHANGED` (entry enabled, disabled, connected, failed, removed) → `async_follow_entries` of each hub → `_async_relay` → `async_place_device` moves the device; or the setup of an own entry that connects → `async_place_root` takes it → each entry adds or drops its entities, whose registry entries stay → `async_sweep` removes those nothing provides. |
| Removal of an entry | `async_remove_entry` → `_async_hand_over`: each device to the entry it stands for, with its entities → Home Assistant removes what is left. |
| Camera found on the network | `TapoKasaCameraSearch` → datagram to the broadcast addresses and, when the hub is on another network and a sweep is due, to the hosts of its /24 network → answer → discovery flow → own entry → the device of the camera moves to it. |
| Sub-GHz event | `TapoKasaHubEvents` cycle (1 to 5 s) → `get_trigger_logs` relayed per child → `TapoKasaTriggerTracker` → `TapoKasaTriggerEvent` fires. |
| Ring | Doorbell → UDP 20005 → `TapoKasaRingListener` → `rings.py` dispatcher signal (or refresh of every doorbell of a hub) → `doorbell` event entity; also a change of `LAST_ALARM` seen at refresh. |
| Pairing | `pair` button → scan (`begin_scanning_child_device` / `startScanChildDevice`) → found devices polled → `add_child_device_list` / `addScanChildDeviceList` → next complete child list adopts them. |
| Still | Camera entity → `TapoKasaCoordinator.async_media` → `TapoKasaMediaSession.async_snapshot` (media port 8800) → JPEG; else a picture of the stream component, fed by the relay. |
| Live video | Browser → WebRTC provider (`live` address), or stream component over HLS (`segments` address) → `TapoKasaRelay` → `TapoKasaRtspFeed`, one session per stream → RTSP of the device (port 554) with the camera account; never through the media session. |
| Recording | Media browser → `TapoKasaMediaSource` → `TapoKasaRecordingView` → `TapoKasaRecordings` listing + `async_download` → spooled MPEG-TS → ffmpeg remux → cached MP4. |
| Speaker | `media_player.play_media` → ffmpeg to A-law → `async_talk` on the media session. |
| Clock | Option or button → `TapoKasaOnvifClient.async_set_time` (camera) or `set_device_time` (smart hub). |
| Firmware | Update entity → `checkFirmwareVersionByCloud` daily → `FIRMWARE_LATEST` read at refresh → install with `startFirmwareUpgrade` (native `do` as a fallback) → status polled; smart hub or sub-GHz device: `get_latest_fw` daily, `get_fw_download_state` hourly, `fw_download`. |

## Extending the integration

### A new setting of an existing device

1. **Read**: if the value is not in a result already read, add a `TapoKasaQuery` constant to `client/catalog.py` with its method, parameters, `kinds`, `component` (only when that component predicts the answer exactly; `alternatives` and `ungated` when needed), `children`/`root`, `interval` for a setting that changes rarely, and append it to `CAMERA_QUERIES` (or `SMART_QUERIES`). If the section is per lens, add it to `LENS_QUERIES`; if several platforms read it, to `SHARED_QUERIES` of `coordinator.py`. Add a test to `tests/test_client_catalog.py` if the query has a helper. A value a hub lists for a sub-GHz device needs no read: describe it on `CHILD_ENTRY`.
2. **Description**: add an entry to the description tuple of the platform (`SWITCHES`, `SELECTS`, `NUMBERS`…) with `key`, `translation_key`, `query`, `path`, `kinds`, and for a write `method` (plus `write_path`, `encode_fn`, `rewrite`, `request_fn`, `per_lens`, `refresh_delay` when needed). Capability tests go in `exists_fn`, transient conditions in `available_fn`. Nothing else is needed: `async_track_entities` creates the entity when the value appears.
3. **Texts**: entity name (and states) under `entity.<platform>.<translation_key>` in `translations/en.json`, and the 27 language files updated together. An icon under the same key in `icons.json` (with `state` icons when relevant).
4. **Simulated device**: add the read (and the write) to the device description of every model in `tests/fixtures` that has the feature, with anonymised values; a write handled by a callable or selection when the device answers by parameters. `tests/ledger.py` fails while a member or component of a description is neither used nor declared as left aside.
5. **Tests and snapshots**: extend the platform test (state, write request asserted through `fake_device.writes()`, refusal translated; `tests/platform_layers.py` runs the generic checks over every description), then update the snapshots (`pytest --snapshot-update`) and review the diff. Diagnostics snapshots change too when a device description gains a read.
6. **Quality scale and docs**: update `quality_scale.yaml` if a rule is affected, and the device document of the feature.

### A new device family

1. **Identification**: teach `_identify` in `client/probe.py` the family name and encryption scheme the device announces (or the HTTP fallback), and `device_kind` in `client/device.py` the kind it maps to (add a `TapoKasaDeviceKind` member if needed). A sub-GHz category maps to a kind in `_CATEGORY_KINDS` of `client/models.py`. Families the client must not drive stay in `_UNDRIVEN_FAMILIES` or are refused by `device_kind`.
2. **Transport**: when the device uses a scheme not yet spoken, implement a `TapoKasaTransport` subclass in its own module registered with `@register_transport` for a new `TapoKasaEncryption` member, keep the rule that nothing secret is logged, add it to `_STRENGTHS` of `client/probe.py`, and add a wire simulation in `tests/wire_<scheme>.py`.
3. **Dialect**: a new request envelope needs a `TapoKasaDialect` member, its `_Rules` in `client/protocol.py`, an entry in `_VOCABULARIES` (queries, identity read, identity path) and `_NEGOTIATIONS` (reads at connection) in `client/device.py`, and its unknown-method code in `tests/fake_device.py`.
4. **Reads and entities**: queries with `kinds` set to the new kind, then descriptions as above. Identity parsing (`_info`) must yield name, model, MAC, firmware and hardware versions.
5. **Config flow**: the login form depends on the dialect (`_LOGIN_SCHEMAS`); the DHCP matchers of `manifest.json` may need the new host name or MAC prefix.
6. **Tests**: a device description `tests/fixtures/<kind>_<model>.json` with anonymised answers, setup and platform tests through the conftest `fixture_name` parameter, and the device document under `docs/devices/`.

## Test harness

The tests run against devices simulated on the wire, so the real client code runs unchanged from the socket or HTTP request up to the entity.

| File | Role |
| --- | --- |
| `tests/conftest.py` | Shared set-up. Every Home Assistant test is isolated (`isolated_client`): no network, no real waits, streams and ffmpeg version mocked, event manager disabled unless the test asks for `onvif`. `fixture_name` (default `camera_c225`) selects the device description, `fake_device` loads it, `encryption` follows it (passthrough, KLAP, AES or TPAP), `wire` registers it behind the matching wire simulation, `platforms` limits `_PLATFORMS`, `stream_account` and `options` shape the `MockConfigEntry` (`config_entry_of`: fixed `ENTRY_ID`, unique id = MAC identifier of the device, data as the config flow stores them, `entry_data`, the kind and the identifier of the device included, `stored_identity`), `own_device`, `own_entry_of` and `async_add_own_entry` give a camera a hub lists an entry of its own, `product_keys` and `identifier_of` the keys of the devices of a hub, `give_unpair_button` the button by which the registry tells a sub-GHz device, `init_integration` sets it up, `advance` moves time and runs scheduled refreshes, `mock_setup_entry` stops setup in flow tests. |
| `tests/fake_device.py` | `FakeDevice`: the device side once the channel protection is removed. A table `responses` maps a method to a result object, an error code, a callable of the parameters, a `FakeSelection` choosing by parameter pattern, or a list served one per call. It handles batches (`multipleRequest`) with misbehaviours (`drop`, `unnamed`, `reverse`, `halt`), relays to `children` in both dialects, native verbs, paging (`start_index`, `page_size`), trigger logs, pairing scans, and logs `wire` and `calls`; `writes()` lists the calls that may change something. `FakeTransport` is a cipherless transport for the layers above transports. |
| `tests/wire_passthrough.py`, `wire_klap.py`, `wire_aes.py`, `wire_tpap.py` | Device side of each transport on the HTTP mock: camera HTTPS channel (digest login, encrypted session, login suspension, session expiry and displacement), KLAP handshakes and requests, AES handshake, login and token, SPAKE2+ login and AES-128-CCM frames, each with fault injection. |
| `tests/wire_discovery.py`, `wire_media.py`, `wire_onvif.py`, `wire_ring.py` | UDP discovery ports (header, checksum and RSA key checked), media port, ONVIF SOAP services with WS-Security checks and pull-point subscriptions, ring port socket. |
| `tests/doorbells.py` | Doorbells of the ring tests: a doorbell reached directly, or a hub that pairs one or two, with what they report as their last alarm, the rings they announce and the state their event entities show. |
| `tests/wire_rtsp.py` | `FakeRtspCamera`: video streams of a camera, with the login, the number of viewers served at once and the defects of the real ones (an announced rate above the real one, reports with a false clock, notes after the pictures, two pictures of one time), in memory or on 127.0.0.1. `FakeRtspReader`: a player that tells the pictures and the times it got. Both write and read their bytes on their own, so that a fault of `client/rtsp.py` does not hide itself. |
| `tests/loop_clock.py` | Clock of the event loop moved by hand (`stopped_clock`), so that the tests of the live video and of the waits between attempts wait for nothing and know the very second of each event. |
| `tests/faults.py` | `FaultPlan`: records a clean run step by step (each HTTP exchange and the methods it carried), then breaks each step in turn to check that no failure leaves the integration in a wrong state and that a write reaches the device at most as often as in the clean run: a write an HTTP fault kept from the device is sent again only when the status tells a request the device turned down for its session (`UNRUN_STATUSES` of `tests/test_faults.py`: 403 for KLAP, 401 for the camera channel and TPAP). |
| `tests/ledger.py` | Ledger of the components and members the device descriptions hold that the integration leaves aside, so that a test fails on a fact nobody decided about. |
| `tests/platform_layers.py` | Checks generated from the entity descriptions and run by every platform test over every device description (state follows the device, writes reach the device, refusals are translated). |
| `tests/strategies.py` | Hypothesis strategies of device answers for the property tests of the parsers. |
| `tests/conformance/` | Replay of a public set of device dumps through the client and a full setup of the integration, run as a job of its own ([Scheduled jobs](#scheduled-jobs)): `fetch.py` downloads and verifies the dumps, `convert.py` turns each into a `FakeDevice`, `replay.py` plays it, `expectations.py` tells what each family has to reach, `report.py` writes the summary and the issue. `synthetic.py` writes dumps of the same form from the fixtures of the repository, on which the tools themselves are tested. |

Device descriptions in `tests/fixtures` (one JSON file per model and situation, `{"dialect", "responses", "page_size", "children"}`, with `by_params` selections) hold anonymised answers:

| File | Device | Dialect |
| --- | --- | --- |
| `camera_c100.json`, `camera_c225.json` (default), `camera_c246d.json` | Fixed indoor, pan and tilt, and dual-lens cameras | camera |
| `doorbell_d225.json` | Doorbell (D225) | camera |
| `chime_d100c.json`, `chime_d100c_shared.json` | Chime (D100C), and the same chime answering fewer reads (no component negotiation) | smart (KLAP) |
| `hub_h200.json`, `hub_h200_doorbell.json`, `hub_h200_empty.json`, `hub_h200_sensors.json` | Camera hub H200 with a battery camera, with a doorbell, with nothing paired, and with a camera and sub-GHz devices (button, contact, temperature and humidity sensors, valve) | camera |
| `hub_h500.json`, `hub_h500_ipcamera.json`, `hub_h500_cameras.json` | Camera hub H500, with a camera in its child list listed as `camera` and as `ipcamera`, and with two cameras listed apart (`getGeneralDeviceList`) while both child lists come without any list | camera |
| `hub_h100.json`, `hub_h100_empty.json`, `hub_h100_legacy.json`, `hub_h100_klap.json`, `hub_h100_tpap.json`, `hub_h100_paged.json` | Smart hub H100 on AES with every sub-GHz kind (a smoke sensor standing for an `accessory`), with nothing paired, on firmware 1.2.3; on KLAP; on TPAP; and with a child list in several pages | smart |
| `hub_h110.json` | Smart hub H110 with sub-GHz devices and infrared remotes (category `ir.remote`, skipped) | smart (KLAP) |
| `hub_kh100.json`, `hub_kh100_sensors.json`, `hub_kh100_klap.json`, `hub_kh100_tpap.json` | Smart hub KH100 on AES with KE100 and KE110 valves, with a valve and a temperature and humidity sensor; on KLAP; on TPAP | smart |

Test modules come in two groups: `test_client_*.py` exercise the client package alone (crypto, HTTP, each transport, probe, protocol, catalogue, device, triggers, unknown values, media, digest challenges, MPEG-TS, ONVIF, recordings, ring, stream paths, RTSP messages, packets, sessions, feeds and relay, models, errors, package boundaries), and the others exercise the Home Assistant layer (`test_init`, `test_config_flow`, `test_coordinator`, `test_entity`, the device model: `test_identity` for the pure rules, `test_ownership` with one scenario per change of owner, removal, restart or power cut, `test_registry` for the stability of the unique ids and of the registries over every device description, `test_registry_contract` for the behaviours of Home Assistant all of it rests on; `test_discovery` and `test_hub_discovery` for the camera search, one module per platform, `test_relay`, `test_camera_stream`, which plays films and the simulated camera, through the real relay, with the real stream component and PyAV, `test_events`, `test_disabled_sensors` and `test_repairs` for the detection sensors left disabled and the fix flow of their issue, `test_hub_events`, `test_rings` for the rings announced or reported around an outage, `test_clock`, `test_retry`, `test_services`, `test_diagnostics`, `test_media_source`, `test_media_view`, `test_translations`). State-machine and concurrency tests (`test_hub_machine`, which plays random histories of a hub, of its cameras and of their entries against a model of the products, `test_transport_machine`, `test_concurrency`, `test_rewrites` for the writes that send back more than the setting they change) and the harness self-tests (`test_fake_device`, `test_wire_rtsp`, `test_faults`, `test_fixtures`, `test_harness`, `test_ledger`, `test_own_fixtures`, `test_suite`) complete them. Each platform test renders its entities with `snapshot_platform` into `tests/snapshots/test_<platform>.ambr` (syrupy), as do the diagnostics, the device registry (`test_init.ambr`), the ledger of the registries (`test_registry.ambr`) and the media browser (`test_media_source.ambr`). Coverage is measured with branches (`pyproject.toml`), and every module is covered in full; mypy runs in strict mode over the package. A test that hangs fails after 60 seconds, with the stack of every thread.

The property tests and the state machines draw as many examples as the Hypothesis profile named by `HYPOTHESIS_PROFILE` gives, or the `--hypothesis-profile` option of pytest, which `validate.yml` passes, since a shared workflow does not receive the environment of its caller:

| Profile | Examples per test | Use |
| --- | --- | --- |
| `default` | 100 | A developer |
| `ci` | 200, the same at every run | The checks of a change |
| `nightly` | 5000, with the blob that replays a failure | The nightly run |

### Scheduled jobs

The checks of a change run on push and pull request. `validate.yml` runs the validators of Home Assistant and of the Marketplace, the check of the JSON files, then mypy and the whole suite once with its coverage, on the latest stable Home Assistant and on the minimum supported one; `security.yml` audits the dependencies and scans the code and the workflows; `compliance.yml` checks that nothing of a third-party dump is in the repository. The snapshots describe the stable version, and the minimum one does not compare them. What takes too long for a change, or looks for what a single run cannot show, runs on a schedule, and by hand:

| Workflow | When (UTC) | What it runs |
| --- | --- | --- |
| `faults.yml` | Every night, 00:05 | The exhaustive fault plan (`-m exhaustive tests/test_faults.py`): every fault at every step it applies to, which `tests/conftest.py` leaves out of a run that does not select it |
| `flaky.yml` | Every night, 01:15 | The whole suite in three random orders, then fifty repetitions of the modules that depend the most on tasks, on time and on the registries, in three groups: events, coordinator, protocol and concurrency; discovery and registries; ownership, whose repetitions two runners share, twenty-five each |
| `validate.yml` | Every night, 02:17 | The checks of a change, which a new Home Assistant can fail without any change here |
| `conformance.yml` | Every night, 02:30, and before each release | `replay`: the public set of device dumps, at a pinned commit; `properties`: the property tests under the `nightly` profile; `histories`: the random histories of a hub entry, one runner per set of hubs, since such a process takes several gigabytes; `report`: opens, comments or closes the one issue of the nightly failures |
| `security.yml` | Every night, 03:43 | The checks of a change, since a vulnerability is published without any change here |
| `mutation.yml` | Every Sunday, 03:00 | Mutation testing of the client package, with the score of each module in the job summary |
| `preview.yml` | Every Thursday, 04:37 | mypy and the suite on the development version of Home Assistant, without comparing the snapshots nor running the tests marked `long`, a sample of the fault plan and the random histories of a hub entry, which tell nothing of what Home Assistant changes |
| `requirements.yml` | Every Monday, 06:11, and on a change of the manifest | The installation and the import of the dependencies in the stable and beta images of Home Assistant, on both processor architectures |

`release.yml` is run by hand on `main`, once the notes of the release are saved in a draft whose tag is `v` followed by the version of the manifest. It replays the dumps first, without the property tests and the histories. The shared workflow it then calls checks that the manifest and the metadata for the Marketplace agree, adds the archive to the draft and publishes it, which creates the tag. It publishes nothing from another branch, without a single draft for the version, or when the tag already exists. The replay runs on the latest stable Home Assistant: a new version can stop a release without any change here.

`validate.yml`, `security.yml`, `preview.yml`, `requirements.yml` and `release.yml` call the workflows of [hassio-harness](https://github.com/svalsemey/hassio-harness), which other integrations share. The other workflows belong to this integration, and install their tests with the action of `.github/actions/install-tests`, so that every job runs on the packages Home Assistant pins.

- **Replay a random order.** The seed is in the header of the run: `pytest -p randomly --randomly-seed=SEED`, with `requirements_flaky.txt`.
- **Repeat a snapshot test: never.** A snapshot is named after the id of its test, to which the repetition is added, so the snapshot test of a module added to a repeated group is deselected by name in `flaky.yml`, as `tests/test_event.py::test_entities` is.
- **Keep the dumps out of the repository.** They are downloaded at run time, checked against pinned checksums, read as data only and deleted at the end of the job; they are never committed, cached, uploaded or printed. Only the names of the dumps, their outcomes, counts and the members the ledger does not know leave the job. A manual run can take another commit, with its checksums.
- **Add a property test.** The nightly run selects the tests by the `hypothesis` marker, which Hypothesis gives to a test it runs through `given` but not to a function that runs a state machine: that one carries the marker explicitly. A test that sets its own number of examples escapes the profile. `tests/test_suite.py` holds both rules, and the list of the hubs of `histories` to that of the test.
- **Read a mutation score.** A mutant counts as detected when a test fails, times out or crashes; one that strict typing rejects, or that is skipped, is left out. Only the tests of the client run (`[tool.mutmut]` of `pyproject.toml`). A module that loses more than two points since the previous scheduled run opens or updates the issue labelled `mutation`, and a mutant without verdict fails the run.

## Entity map

Every entity of the integration, with the read that brings its value and the request it sends. Conventions:

- **Key**: the description key; the translation key is the same unless noted. Entities without a translation key take their name from their device class (`battery`, `signal_strength`, `restart`, `firmware`) or are the main entity of the device (`camera`).
- **Provider**: the entities of a camera or doorbell come from the entry that owns its registry device, except those read from `GENERAL_ENTRY`, which always come from the hub (see [Owner of a device](#owner-of-a-device)).
- **Kinds**: camera, doorbell, camera hub, smart hub, chime, and the sub-GHz kinds (motion, contact, leak, climate sensor, button, switch, thermostat, accessory; "sub-GHz" for all of them). "(root)" means only a device reached directly, "(child)" only a camera or doorbell paired with a camera hub; otherwise both. A sub-GHz device is reached through a smart hub or a camera hub alike. The entity is still created only when the device reports the value (and passes the `exists_fn`, `component` and query gates).
- **Reads**: catalogue constant of `client/catalog.py`, its wire method, and the path of the value when useful. `CHILD_ENTRY` is the entry the hub lists for a sub-GHz device (`get_child_device_list` of a smart hub, `getChildDeviceList` of a camera hub), read with every refresh of the hub.
- **Sends**: wire method and where the value goes in its parameters; "per lens" means the parameters name the main lens of a multi-lens camera (`per_lens`); "none" means the entity is read-only or only keeps a parameter.
- Disabled by default: `intrusion`, `package_pickup`, `leak_alarm`, `temperature_warning`, `humidity_warning`, `double_press`, `summer_mode`, `external_sensor`, `boost`, `hold`, `hub_recording`, `continuous_recording`, `backup_wifi` (binary sensors), `format_sd_card`, `ptz_calibrate`, `sync_clock`, `unpair`, `restart` of a sub-GHz device (buttons), `motion`, `contact`, `leak`, `comfort`, `press` (events), `minimum_temperature`, `maximum_temperature` (numbers), `sd_stream`, `second_lens_sd_stream`, `signal_strength`, `ssid`, `ip_address`, `device_time`, `alarm_source`, `memory_usage`, `jamming_signal_strength`, `report_interval`, `temperature_comfort`, `humidity_comfort`, `temperature_comfort_deviation`, `leak_status`, `valve_state`, `humidity_offset`, `usage_today`, `usage_past_7_days`, `usage_past_30_days`, `boost_end`, `hold_end`, `next_schedule`, `clock_offset`, `sd_card_total_space`, `sd_card_free_space`, `oldest_recording` (sensors), `diagnose_mode`, `rich_notifications`, `alarm_trigger`, `led` of a light switch paired with a hub (switches), `reboot_time`, `light_frequency`, `tamper_detection_sensitivity`, `time_zone` (selects).

### Binary sensors

The binary sensors of cameras and doorbells take their state from ONVIF events, not from a read; the read only tells whether the device has the detection and whether it is turned on. They exist for a camera or doorbell reached directly that streams and whose entry has a camera account, and send nothing to the device (the event manager holds an ONVIF pull-point subscription). The binary sensors of hubs and sub-GHz devices take their state from a read.

| Key | Kinds | Reads (existence) | Sends | Device document |
| --- | --- | --- | --- | --- |
| `motion` | camera, doorbell (root) | `MOTION_DETECTION` (`getDetectionConfig`) | none | [Detection](../devices/cameras/detection.md) |
| `person` | camera, doorbell (root) | `PERSON_DETECTION` (`getPersonDetectionConfig`) | none | [Detection](../devices/cameras/detection.md) |
| `vehicle` | camera, doorbell (root) | `VEHICLE_DETECTION` (`getVehicleDetectionConfig`) | none | [Detection](../devices/cameras/detection.md) |
| `pet` | camera, doorbell (root) | `PET_DETECTION` (`getPetDetectionConfig`) | none | [Detection](../devices/cameras/detection.md) |
| `line_crossing` | camera, doorbell (root) | `LINE_CROSSING_DETECTION` (`getLinecrossingDetectionConfig`) | none | [Detection](../devices/cameras/detection.md) |
| `intrusion` | camera, doorbell (root) | `DEVICE_INFO` with component `intrusionDetection` | none | [Detection](../devices/cameras/detection.md) |
| `tamper` | camera, doorbell (root) | `TAMPER_DETECTION` (`getTamperDetectionConfig`) | none | [Detection](../devices/cameras/detection.md) |
| `package_delivery` | camera, doorbell (root) | `DEVICE_INFO` with component `packageDetection` | none | [Detection](../devices/cameras/detection.md) |
| `package_pickup` | camera, doorbell (root) | `DEVICE_INFO` with component `packageDetection` | none | [Detection](../devices/cameras/detection.md) |
| `overheated` | smart hub, chime | `SMART_INFO` (`get_device_info`, `overheated`) | none | [Hubs](../devices/hubs.md) |
| `cloud_connection` | smart hub, chime, sub-GHz | `SMART_CLOUD` (`get_connect_cloud_state`, `status` 0 = connected) | none | [Hubs](../devices/hubs.md) |
| `battery_low` | sub-GHz | `CHILD_ENTRY` (`at_low_battery`, else `is_low`) | none | [Hub children](../devices/hub-children.md) |
| `motion` | motion sensor | `CHILD_ENTRY` (`detected`) | none | [Hub children](../devices/hub-children.md) |
| `contact` | contact sensor | `CHILD_ENTRY` (`open`, else `is_open`) | none | [Hub children](../devices/hub-children.md) |
| `moisture` | leak sensor | `CHILD_ENTRY` (`water_leak_status`) | none | [Hub children](../devices/hub-children.md) |
| `leak_alarm` | leak sensor | `CHILD_ENTRY` (`in_alarm`) | none | [Hub children](../devices/hub-children.md) |
| `temperature_warning`, `humidity_warning` | sub-GHz with `comfort_temperature` / `comfort_humidity` | `CHILD_ENTRY` (`current_temp_exception`, `current_humidity_exception`, non-zero) | none | [Hub children](../devices/hub-children.md) |
| `double_press` | button | `SMART_DOUBLE_CLICK` (`get_double_click_info`, `enable`) | none | [Hub children](../devices/hub-children.md) |
| `valve_error` | thermostat | `CHILD_ENTRY` (`trv_states` lists `device_error`) | none | [Hub children](../devices/hub-children.md) |
| `summer_mode` | thermostat with `shutdown_mode` | `CHILD_ENTRY` (`trv_states` lists `shutdown`) | none | [Hub children](../devices/hub-children.md) |
| `external_sensor` | thermostat | `SMART_TEMP_CORRECTION` (`get_temperature_correction`, `using_other_temp_sensor`) | none | [Hub children](../devices/hub-children.md) |
| `boost` | thermostat with `boost_mode` | `CHILD_ENTRY` (`boost`) | none | [Hub children](../devices/hub-children.md) |
| `hold` | thermostat with `holdon_mode` | `CHILD_ENTRY` (`hold_on`) | none | [Hub children](../devices/hub-children.md) |
| `hub_recording` | camera, doorbell listed apart by a camera hub | `GENERAL_ENTRY` (`hub_storage_enabled`) | none | [Camera hubs](../devices/camera-hubs.md#cameras-listed-apart-getgeneraldevicelist) |
| `continuous_recording` | camera, doorbell listed apart by a camera hub | `GENERAL_ENTRY` (`plan_24h_record`) | none | [Camera hubs](../devices/camera-hubs.md#cameras-listed-apart-getgeneraldevicelist) |
| `backup_wifi` | camera, doorbell listed apart by a camera hub | `GENERAL_ENTRY` (`wifi_backup_enabled`) | none | [Camera hubs](../devices/camera-hubs.md#cameras-listed-apart-getgeneraldevicelist) |

### Buttons

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `restart` (device class) | camera, doorbell, camera hub (root) | `DEVICE_INFO` (`getDeviceInfo`) | `rebootDevice` `{"system": {"reboot": "null"}}`, once, no refresh | [System](../devices/cameras/system.md) |
| `restart` (device class) | smart hub, chime | `SMART_INFO` (`get_device_info`) | `device_reboot` `{"delay": 1}` | [Hubs](../devices/hubs.md), [Chimes](../devices/chimes.md) |
| `restart` (device class) | sub-GHz | `CHILD_ENTRY` | `device_reboot` `{"delay": 1}`, relayed | [Hub children](../devices/hub-children.md) |
| `format_sd_card` | camera, doorbell, camera hub (root), component `sdCard`, card inserted | `STORAGE` (`getSdCardStatus`) | `formatSdCard` `harddisk_manage.format_hd = "1"`, then cached recordings deleted | [Storage and recordings](../devices/cameras/storage-and-recordings.md) |
| `ptz_calibrate` | camera, doorbell (component `ptz`), privacy mode off | `PRESETS` (`getPresetConfig`) | `manualCalibrate` `motor.manual_cali` | [Pan and tilt](../devices/cameras/ptz.md) |
| `pan_left`, `pan_right`, `tilt_up`, `tilt_down` | camera, doorbell (component `ptz`), privacy mode off | `PRESETS` (`getPresetConfig`) | `motorMove` `motor.move = {x_coord, y_coord}` (± `move_step`), no refresh | [Pan and tilt](../devices/cameras/ptz.md) |
| `play_chime` | chime with a ringtone | `CHIME_ALARMS` (`get_chime_alarm_configure`) | `play_alarm` `{alarm_type, alarm_volume, alarm_duration}` from `ring_tone`, `ring_volume`, `ring_duration` | [Chimes](../devices/chimes.md) |
| `sync_clock` | camera, doorbell (root, streaming, camera account) | `CLOCK` (`getClockStatus`) | ONVIF `SetSystemDateAndTime` | [System](../devices/cameras/system.md) |
| `sync_clock` | smart hub (component `time`) | `SMART_TIME` (`get_device_time`) | `set_device_time` `{timestamp, time_diff, region}` | [Hubs](../devices/hubs.md) |
| `pair` | smart hub (component `child_quick_setup`), camera hub (component `childQuickSetup`) | `SMART_INFO` or `DEVICE_INFO`; categories `SMART_CHILD_CATEGORIES` / `CHILD_CATEGORIES` | `begin_scanning_child_device` / `startScanChildDevice`, `get_scan_child_device_list` / `getScanChildDeviceList` every 3 s, `add_child_device_list` / `addScanChildDeviceList` | [Hubs](../devices/hubs.md), [Camera hubs](../devices/camera-hubs.md) |
| `unpair` | sub-GHz | `CHILD_ENTRY` | `remove_child_device_list` / `removeChildDeviceList` `{child_device_list: [{device_id}]}` to the hub | [Hubs](../devices/hubs.md), [Camera hubs](../devices/camera-hubs.md) |

### Cameras

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `camera` (main entity, no name) | camera, doorbell | `DEVICE_INFO` (`getDeviceInfo`); `LENS_MASK` for on/off; `MOTION_DETECTION` for motion detection | RTSP `stream1` (streaming device with camera account) or media `download` snapshot (stills); turn on/off: `setLensMaskConfig`; motion detection: `setDetectionConfig` (per lens); actions: see [Actions](#actions) | [Cameras](../devices/cameras/README.md) |
| `sd_stream` | camera, doorbell (root, streaming, camera account) | `DEVICE_INFO` | RTSP `stream2` | [Cameras](../devices/cameras/README.md) |
| `second_lens` | dual-lens camera (root, streaming, camera account) | `DEVICE_INFO`, `LENSES` (`getAllChnInfo`) | RTSP `stream6` | [Cameras](../devices/cameras/README.md) |
| `second_lens_sd_stream` | dual-lens camera (root, streaming, camera account) | `DEVICE_INFO`, `LENSES` | RTSP `stream7` | [Cameras](../devices/cameras/README.md) |

### Climate

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `thermostat` (main entity, no name) | thermostat (component `temp_control`) | `CHILD_ENTRY` (`current_temp`, `target_temp`, `min_control_temp`, `max_control_temp`, `temp_unit`, `frost_protection_on`, `trv_states`, `current_humidity`) | `set_device_info` `{target_temp}` and/or `{frost_protection_on}` | [Hub children](../devices/hub-children.md) |

### Events

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `doorbell` | doorbell | `DEVICE_INFO`; `LAST_ALARM` (`getLastAlarmInfo`, `system.last_alarm_info`) for rings missed by the listener | none (ring datagrams on UDP 20005) | [Doorbells](../devices/doorbells.md) |
| `button` (no name; key `button`) | button (component `trigger_log`), S200B and S200D | trigger log (`get_trigger_logs`): `singleClick` → `single_press`, `doubleClick` → `double_press`, `rotation` → `rotate_clockwise` for a positive `rotate_deg`, `rotate_counterclockwise` for a negative one, with attribute `degrees` (an angle of 0 or none fires nothing) | none | [Hub children](../devices/hub-children.md) |
| `motion_event` (translation key `motion`) | motion sensor (component `trigger_log`) | trigger log: `motion` | none | [Hub children](../devices/hub-children.md) |
| `contact_event` (translation key `contact`) | contact sensor (component `trigger_log`) | trigger log: `open`, `close`, `keepOpen` | none | [Hub children](../devices/hub-children.md) |
| `leak` | leak sensor (component `trigger_log`) | trigger log: `waterLeak`, `waterDry` | none | [Hub children](../devices/hub-children.md) |
| `comfort` | climate sensor (component `trigger_log`) | trigger log: `tooDry`, `tooWet` / `tooHumid`, `tooHot`, `tooCold` | none | [Hub children](../devices/hub-children.md) |
| `press` | switch (component `trigger_log`) | trigger log: presses with the state they set | none | [Hub children](../devices/hub-children.md) |

### Lights

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `spotlight` | camera, doorbell with a white lamp | `WHITE_LAMP_STATUS` (`getWhitelampStatus`, `status`), read again before switching | `reverseWhitelampStatus` `image.reverse_wtl_status = ["null"]` when the state differs | [Image and light](../devices/cameras/image-and-light.md) |
| `forced_spotlight` | camera, doorbell with a white lamp | `IMAGE` (`getLdc`, `image.switch.force_wtl_state`) | `setLdc` `image.switch.force_wtl_state` (per lens) | [Image and light](../devices/cameras/image-and-light.md) |
| `floodlight` | camera, doorbell | `FLOODLIGHT_STATUS` (`getFloodlightStatus`); level `FLOODLIGHT_CONFIG` (`getFloodlightConfig`), range `FLOODLIGHT_CAPABILITY` | `manualFloodlightOp` `floodlight.manual_floodlight_op.action = start/stop`; `setFloodlightConfig` `floodlight.config.intensity_level` (digits) | [Image and light](../devices/cameras/image-and-light.md) |
| `night_light` | camera, doorbell | `NIGHT_LIGHT` (`getNightlightStatus`, `state`, `intensity`) | `manualNightlightOp` `nightlight.manual_nightlight_op.state`; `setNightlightConfig` `nightlight.config.intensity` | [Image and light](../devices/cameras/image-and-light.md) |

### Media players

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `speaker` | camera, doorbell | `AUDIO` (`getAudioConfig`, `audio_config.speaker.volume`) | media `talk` (8 kHz A-law); volume `setSpeakerVolume` `audio_config.speaker.volume` | [System](../devices/cameras/system.md), [Media](../protocols/media.md) |
| `music_player` | camera with music (baby monitors) | `MUSIC_CONFIG` (`getMusicConfig`), `MUSIC_LIST` (`getMusicList`) | `setMusicState` `music.set_music_play_state = {state, songindex}`; `setMusicConfig` `music.config.volume` / `music.config.playmode` | [Cameras](../devices/cameras/README.md) |

### Numbers

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `speaker_volume` | camera, doorbell | `AUDIO` (`audio_config.speaker.volume`) | `setSpeakerVolume` `audio_config.speaker.volume` | [System](../devices/cameras/system.md) |
| `microphone_volume` | camera, doorbell | `AUDIO` (`audio_config.microphone.volume`) | `setMicrophoneVolume` `audio_config.microphone.volume` | [System](../devices/cameras/system.md) |
| `motion_detection_digital_sensitivity` (translation key `motion_detection_sensitivity`) | camera, doorbell | `MOTION_DETECTION` (`motion_detection.motion_det.digital_sensitivity`) | `setDetectionConfig` same path (per lens) | [Detection](../devices/cameras/detection.md) |
| `spotlight_intensity` | camera, doorbell with a white lamp | `WHITE_LAMP_CONFIG` (`getWhitelampConfig`, `image.switch.wtl_intensity_level`), maximum from `WHITE_LAMP_CAPABILITY` | `setWhitelampConfig` same path (per lens) | [Image and light](../devices/cameras/image-and-light.md) |
| `siren_volume` | camera hub | `HUB_SIREN_CONFIG` (`getSirenConfig`, `volume`) | `setSirenConfig` `siren.volume` | [Camera hubs](../devices/camera-hubs.md) |
| `siren_volume` | camera, doorbell with flat alarm settings (battery, hub child) | `ALARM_CONFIG` (`getAlarmConfig`, `siren_volume` or `alarm_volume`) | `setAlarmConfig` `msg_alarm.siren_volume` / `msg_alarm.alarm_volume` | [Alarm](../devices/cameras/alarm.md) |
| `siren_volume` | camera, doorbell with an alarm section | `ALERT_CONFIG` / `ALERT_CONFIG_BASIC` (`getAlertConfig`, `msg_alarm.chn1_msg_alarm_info.alarm_volume`) | `setAlertConfig` whole `msg_alarm.chn1_msg_alarm_info` section | [Alarm](../devices/cameras/alarm.md) |
| `siren_duration` | camera hub | `HUB_SIREN_CONFIG` (`duration`) | `setSirenConfig` `siren.duration` | [Camera hubs](../devices/camera-hubs.md) |
| `siren_duration` | camera, doorbell with flat alarm settings | `ALARM_CONFIG` (`siren_duration` or `alarm_duration`) | `setAlarmConfig` `msg_alarm.siren_duration` / `msg_alarm.alarm_duration` | [Alarm](../devices/cameras/alarm.md) |
| `siren_duration` | camera, doorbell with an alarm section | `ALERT_CONFIG` / `ALERT_CONFIG_BASIC` (`alarm_duration`) | `setAlertConfig` whole section | [Alarm](../devices/cameras/alarm.md) |
| `siren_duration` | smart hub | `SMART_ALARM_CONFIG` (`get_alarm_configure`, `duration`) | `set_alarm_configure` with the whole object read | [Hubs](../devices/hubs.md) |
| `temperature_offset` | thermostat | `CHILD_ENTRY` (`temp_offset`) | `set_device_info` `{temp_offset}` | [Hub children](../devices/hub-children.md) |
| `minimum_temperature`, `maximum_temperature` | thermostat | `CHILD_ENTRY` (`min_control_temp`, `max_control_temp`) | `set_device_info` same member | [Hub children](../devices/hub-children.md) |
| `doorbell_volume` (per paired doorbell) | chime | `CHIME_ALARMS` (`get_chime_alarm_configure`, `<mac>.volume`) | `set_chime_alarm_configure` `{mac, volume}` | [Chimes](../devices/chimes.md) |
| `doorbell_duration` (per paired doorbell) | chime | `CHIME_ALARMS` (`<mac>.duration`) | `set_chime_alarm_configure` `{mac, duration}` (1 to 4 s refused before sending) | [Chimes](../devices/chimes.md) |
| `move_step` (parameter) | camera, doorbell (component `ptz`) | `PRESETS` | none | [Pan and tilt](../devices/cameras/ptz.md) |
| `ring_volume` (parameter) | chime with a ringtone | `CHIME_ALARMS` | none | [Chimes](../devices/chimes.md) |
| `ring_duration` (parameter) | chime with a ringtone | `CHIME_ALARMS` | none | [Chimes](../devices/chimes.md) |

### Selects

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `reboot_time` | camera, doorbell, camera hub (root) | `REBOOT_SCHEDULE` (`getReboot`, `timing_reboot.reboot.time`) | `setReboot` `timing_reboot.reboot` (schedule kept) | [System](../devices/cameras/system.md) |
| `day_night_mode` | camera, doorbell | `LIGHT_FREQUENCY` (`getLightFrequencyInfo`, `image.common.inf_type`) | `setDayNightModeConfig` same path (per lens) | [Image and light](../devices/cameras/image-and-light.md) |
| `night_vision_mode` | camera, doorbell offering night vision modes | `NIGHT_VISION` (`getNightVisionModeConfig`, `image.switch.night_vision_mode`), options from `NIGHT_VISION_CAPABILITY` | `setNightVisionModeConfig` same path (per lens) | [Image and light](../devices/cameras/image-and-light.md) |
| `light_frequency` | camera, doorbell | `LIGHT_FREQUENCY` (`image.common.light_freq_mode`) | `setLightFrequencyInfo` same path (no lens) | [Image and light](../devices/cameras/image-and-light.md) |
| `alarm_mode` | camera, doorbell | first of `ALARM_SOURCES`: `ALERT_CONFIG`, `ALERT_CONFIG_BASIC`, `ALARM_CONFIG`, `ALARM_INFO` | `setAlertConfig` whole section, `setAlarmConfig` flat, or native `set` of the section (oldest firmware) | [Alarm](../devices/cameras/alarm.md) |
| `alarm_sound` | camera, doorbell | same as `alarm_mode`, sound list from the same source | same as `alarm_mode` | [Alarm](../devices/cameras/alarm.md) |
| `siren_sound` | camera hub | `HUB_SIREN_CONFIG` (`siren_type`), options `HUB_SIREN_TYPES` (`getSirenTypeList`) | `setSirenConfig` `siren.siren_type` | [Camera hubs](../devices/camera-hubs.md) |
| `motion_detection_sensitivity` | camera, doorbell | `MOTION_DETECTION` (`motion_detection.motion_det.sensitivity`) | `setDetectionConfig` `motion_detection.motion_det` with word and digital sensitivity (per lens) | [Detection](../devices/cameras/detection.md) |
| `person_detection_sensitivity` | camera, doorbell | `PERSON_DETECTION` (`people_detection.detection.sensitivity`) | `setPersonDetectionConfig` same path, digits 20/50/80 (per lens) | [Detection](../devices/cameras/detection.md) |
| `vehicle_detection_sensitivity` | camera, doorbell | `VEHICLE_DETECTION` | `setVehicleDetectionConfig` (per lens) | [Detection](../devices/cameras/detection.md) |
| `pet_detection_sensitivity` | camera, doorbell | `PET_DETECTION` | `setPetDetectionConfig` (per lens) | [Detection](../devices/cameras/detection.md) |
| `baby_cry_detection_sensitivity` | camera, doorbell | `BABY_CRY_DETECTION` (`getBCDConfig`, `sound_detection.bcd.sensitivity`) | `setBCDConfig` same path (words) | [Detection](../devices/cameras/detection.md) |
| `bark_detection_sensitivity` | camera, doorbell | `BARK_DETECTION` | `setBarkDetectionConfig` | [Detection](../devices/cameras/detection.md) |
| `meow_detection_sensitivity` | camera, doorbell | `MEOW_DETECTION` | `setMeowDetectionConfig` | [Detection](../devices/cameras/detection.md) |
| `glass_break_detection_sensitivity` | camera, doorbell | `GLASS_DETECTION` (`getGlassDetectionConfig`) | `setGlassDetectionConfig` | [Detection](../devices/cameras/detection.md) |
| `tamper_detection_sensitivity` | camera, doorbell | `TAMPER_DETECTION` (`tamper_detection.tamper_det.sensitivity`) | `setTamperDetectionConfig` same path, words (per lens) | [Detection](../devices/cameras/detection.md) |
| `preset` | camera, doorbell (component `ptz`), presets listed, privacy off | `PRESETS` (`getPresetConfig`, `preset.preset`) | `motorMoveToPreset` `preset.goto_preset.id`, no refresh | [Pan and tilt](../devices/cameras/ptz.md) |
| `patrol` | camera, doorbell (component `ptz`), privacy off | `PRESETS` | `cruiseMove` `motor.cruise.coord` or `cruiseStop` `motor.cruise_stop`, no refresh | [Pan and tilt](../devices/cameras/ptz.md) |
| `spotlight_duration` | camera, doorbell with a white lamp | `WHITE_LAMP_CONFIG` (`image.switch.wtl_force_time`) | `setWhitelampConfig` same path (per lens) | [Image and light](../devices/cameras/image-and-light.md) |
| `quick_response` | camera, doorbell with quick responses | `QUICK_RESPONSES` (`getQuickRespList`) | `playQuickResp` `quick_response.play_quick_resp_audio = {id, force}`, no refresh | [Doorbells](../devices/doorbells.md) |
| `lens_linkage` | dual-lens camera | `LENS_LINKAGE` (`getDualCamLinkage`, `dual_cam_linkage.linkage_state`) | `setDualCamLinkage` same path | [Pan and tilt](../devices/cameras/ptz.md) |
| `doorbell_ringtone` (per paired doorbell) | chime | `CHIME_ALARMS` (`<mac>.type`), options `SMART_ALARM_TYPES` (`get_support_alarm_type_list`) | `set_chime_alarm_configure` `{mac, type}` | [Chimes](../devices/chimes.md) |
| `time_zone` | camera, doorbell, camera hub | `TIMEZONE` (`getTimezone`, `system.basic.zone_id`) | `setTimezone` `system.basic = {timezone: "UTC±hh:mm", zone_id}` | [System](../devices/cameras/system.md) |
| `ring_tone` (parameter) | chime with a ringtone | `CHIME_ALARMS`, options `SMART_ALARM_TYPES` | none | [Chimes](../devices/chimes.md) |
| `siren_sound` | smart hub | `SMART_ALARM_CONFIG` (`type`), options `SMART_ALARM_TYPES` | `set_alarm_configure` with the whole object read | [Hubs](../devices/hubs.md) |
| `siren_volume` | smart hub | `SMART_ALARM_CONFIG` (`volume`: `mute`, `low`, `normal`, `high`) | `set_alarm_configure` with the whole object read | [Hubs](../devices/hubs.md) |
| `led_mode` | smart hub | `SMART_LED` (`get_led_info`, `led_rule`) | `set_led_info` with the whole object read | [Hubs](../devices/hubs.md) |
| `temperature_unit` | climate sensor | `CHILD_ENTRY` (`temp_unit`) | `set_temperature_unit` `{temp_unit}` | [Hub children](../devices/hub-children.md) |

### Sensors

All sensors are read-only.

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `battery` (device class) | battery powered camera, doorbell | `DEVICE_INFO` (`device_info.basic_info.battery_percent`) | none | [Power](../devices/cameras/power.md) |
| `signal_strength` (device class) | camera, doorbell, camera hub (root) | `CONNECTION` (`getConnectionType`, `rssiValue`) | none | [System](../devices/cameras/system.md) |
| `signal_strength` (device class) | camera, doorbell (child) | `DEVICE_INFO` (`device_info.basic_info.rssi`) | none | [Camera hubs](../devices/camera-hubs.md) |
| `signal_strength` (device class) | smart hub, chime | `SMART_INFO` (`rssi`) | none | [Hubs](../devices/hubs.md), [Chimes](../devices/chimes.md) |
| `signal_strength` (device class) | sub-GHz | `CHILD_ENTRY` (`rssi`) | none | [Hub children](../devices/hub-children.md) |
| `signal_level` | camera, doorbell, camera hub (root) | `CONNECTION` (`rssi`) | none | [System](../devices/cameras/system.md) |
| `signal_level` | smart hub, chime | `SMART_INFO` (`signal_level`) | none | [Hubs](../devices/hubs.md), [Chimes](../devices/chimes.md) |
| `signal_level` | sub-GHz | `CHILD_ENTRY` (`signal_level`) | none | [Hub children](../devices/hub-children.md) |
| `link_type` | camera, doorbell, camera hub (root) | `CONNECTION` (`link_type`) | none | [System](../devices/cameras/system.md) |
| `ssid` | camera, doorbell, camera hub (root) | `CONNECTION` (`ssid`, Base64) | none | [System](../devices/cameras/system.md) |
| `ssid` | smart hub, chime | `SMART_INFO` (`ssid`, Base64) | none | [Hubs](../devices/hubs.md), [Chimes](../devices/chimes.md) |
| `ip_address` | camera, doorbell, camera hub (root) | `IP_ADDRESS` (`getDeviceIpAddress`, `network.wan.ipaddr`) | none | [System](../devices/cameras/system.md) |
| `ip_address` | smart hub, chime | `SMART_INFO` (`ip`) | none | [Hubs](../devices/hubs.md) |
| `device_time` | camera, doorbell, camera hub | `CLOCK` (`getClockStatus`, `system.clock_status.seconds_from_1970`) | none | [System](../devices/cameras/system.md) |
| `device_time` | chime | `CHIME_TIME` (`get_device_time`, `timestamp`) | none | [Chimes](../devices/chimes.md) |
| `clock_offset` | smart hub | `SMART_TIME` (`timestamp`, compared with Home Assistant time) | none | [Hubs](../devices/hubs.md) |
| `alarm_source` | smart hub | `SMART_INFO` (`in_alarm_source`) | none | [Hubs](../devices/hubs.md) |
| `memory_usage` | smart hub | `SMART_DEVICE_LOAD` (`get_device_load_info`) | none | [Hubs](../devices/hubs.md) |
| `battery` (device class) | sub-GHz | `CHILD_ENTRY` (`battery_percentage`) | none | [Hub children](../devices/hub-children.md) |
| `jamming_signal_strength` | sub-GHz | `CHILD_ENTRY` (`jamming_rssi`) | none | [Hub children](../devices/hub-children.md) |
| `report_interval` | sub-GHz | `CHILD_ENTRY` (`report_interval`) | none | [Hub children](../devices/hub-children.md) |
| `temperature` (device class) | sub-GHz with `temperature` | `CHILD_ENTRY` (`current_temp`, unit `temp_unit`) | none | [Hub children](../devices/hub-children.md) |
| `humidity` (device class) | sub-GHz with `humidity` | `CHILD_ENTRY` (`current_humidity`) | none | [Hub children](../devices/hub-children.md) |
| `temperature_comfort`, `humidity_comfort` | sub-GHz with `comfort_temperature` / `comfort_humidity` | `CHILD_ENTRY` (`current_temp_exception`, `current_humidity_exception`: below, comfortable, above) | none | [Hub children](../devices/hub-children.md) |
| `temperature_comfort_deviation` | sub-GHz with `comfort_temperature` | `CHILD_ENTRY` (`current_temp_exception`) | none | [Hub children](../devices/hub-children.md) |
| `leak_status` | leak sensor | `CHILD_ENTRY` (`water_leak_status`) | none | [Hub children](../devices/hub-children.md) |
| `last_leak` | leak sensor | `CHILD_ENTRY` (`trigger_timestamp`) | none | [Hub children](../devices/hub-children.md) |
| `valve_state` | thermostat | `CHILD_ENTRY` (`trv_states`) | none | [Hub children](../devices/hub-children.md) |
| `humidity_offset` | thermostat | `SMART_CHILD_INFO` (`get_device_info`, `humidity_offset`) | none | [Hub children](../devices/hub-children.md) |
| `boost_end`, `hold_end`, `next_schedule` | thermostat | `SMART_CHILD_INFO` (`boost_remain_time`, `hold_on_remain_time`, `next_schedule_time`, seconds from now) | none | [Hub children](../devices/hub-children.md) |
| `usage_today`, `usage_past_7_days`, `usage_past_30_days` | switch | `SMART_USAGE` (`get_device_usage`, `time_usage.today`, `past7`, `past30`) | none | [Hub children](../devices/hub-children.md) |
| `sd_card_status` | camera, doorbell, camera hub | `STORAGE` (`getSdCardStatus`, `harddisk_manage.hd_info`) | none | [Storage and recordings](../devices/cameras/storage-and-recordings.md) |
| `sd_card_total_space` | camera, doorbell, camera hub reporting sizes | `STORAGE` | none | [Storage and recordings](../devices/cameras/storage-and-recordings.md) |
| `sd_card_free_space` | same | `STORAGE` | none | [Storage and recordings](../devices/cameras/storage-and-recordings.md) |
| `sd_card_usage` | same | `STORAGE` | none | [Storage and recordings](../devices/cameras/storage-and-recordings.md) |
| `oldest_recording` | camera, doorbell reporting `record_start_time` | `STORAGE` | none | [Storage and recordings](../devices/cameras/storage-and-recordings.md) |
| `last_automatic_reboot` | camera, doorbell, camera hub (root) | `REBOOT_SCHEDULE` (`timing_reboot.reboot.last_reboot_time`) | none | [System](../devices/cameras/system.md) |
| `last_alert` | camera, doorbell | `LAST_ALARM` (`system.last_alarm_info.last_alarm_time`) | none | [Detection](../devices/cameras/detection.md) |

### Sirens

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `siren` | camera hub | `HUB_SIREN_STATUS` (`getSirenStatus` with `{"siren": {}}`, `status`); tones `HUB_SIREN_TYPES` | `setSirenConfig` (tone, volume, duration given) then `setSirenStatus` `siren.status = on/off`; read again when the duration ends | [Camera hubs](../devices/camera-hubs.md) |
| `siren` | smart hub (component `alarm`) | `SMART_INFO` (`in_alarm`); tones `SMART_ALARM_TYPES`, stored settings `SMART_ALARM_CONFIG` | `play_alarm` `{alarm_volume, alarm_duration[, alarm_type]}`, `stop_alarm` | [Hubs](../devices/hubs.md) |
| `siren` | camera, doorbell | `ALARM_CONFIG` or the other `ALARM_SOURCES` (existence), `SIREN_STATUS` (`getSirenStatus` with `{"msg_alarm": {}}`) | `setSirenStatus` `msg_alarm.status`, or the first order of `_ORDERS` the camera takes: native `do` `msg_alarm.manual_alarm.action` or `msg_alarm.manual_msg_alarm.action = start/stop`, `setSirenStatus`, `testUsrDefAudio` (assumed state: on for the `timer` of the answer plus 1 s, then off; unknown without a usable timer) | [Alarm](../devices/cameras/alarm.md) |

### Switches

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `privacy_mode` | camera, doorbell | `LENS_MASK` (`getLensMaskConfig`, `lens_mask.lens_mask_info.enabled`) | `setLensMaskConfig` same path | [Image and light](../devices/cameras/image-and-light.md) |
| `led` | camera, doorbell, camera hub (component `led`) | `LED` (`getLedStatus`, `led.config.enabled`) | `setLedStatus` same path | [Image and light](../devices/cameras/image-and-light.md) |
| `led` | chime | `SMART_INFO` (`led_off`, reversed) | `set_led_off` `{led_off}` | [Chimes](../devices/chimes.md) |
| `led` | switch (disabled by default) | `CHILD_ENTRY` (`led_off`, reversed) | `set_led_off` `{led_off}`; after a refusal of that method or of its parameters, `set_device_info` `{led_off}` for the life of the entity | [Hub children](../devices/hub-children.md) |
| `switch` (device class, no name) | switch | `CHILD_ENTRY` (`device_on`) | `set_device_info` `{device_on}` | [Hub children](../devices/hub-children.md) |
| `child_lock` | thermostat with `child_protection` | `CHILD_ENTRY` (`child_protection`) | `set_device_info` `{child_protection}`, else `set_child_protection` `{enable}` | [Hub children](../devices/hub-children.md) |
| `hdr` | camera, doorbell offering HDR (`VIDEO_CAPABILITY`) | `VIDEO_QUALITIES` (`getVideoQualities`, `video.main.hdr`) | `setHDR` `video.set_hdr = {hdr, secname: main}` | [Image and light](../devices/cameras/image-and-light.md) |
| `diagnose_mode` | camera, doorbell, camera hub (root) | `DIAGNOSE_MODE` (`getDiagnoseMode`, `system.sys.diagnose_mode`) | `setDiagnoseMode` same path | [System](../devices/cameras/system.md) |
| `privacy_zones` | camera, doorbell | `PRIVACY_ZONES` (`getCoverConfig`, `cover.cover.enabled`) | `setCoverConfig` same path | [Image and light](../devices/cameras/image-and-light.md) |
| `notifications` | camera, doorbell | `NOTIFICATIONS` (`getMsgPushConfig`, `msg_push.chn1_msg_push_info.notification_enabled`) | `setMsgPushConfig` same path | [System](../devices/cameras/system.md) |
| `rich_notifications` | camera, doorbell | `NOTIFICATIONS` (`rich_notification_enabled`) | `setMsgPushConfig` same path | [System](../devices/cameras/system.md) |
| `motion_detection` | camera, doorbell (root) | `MOTION_DETECTION` (`motion_detection.motion_det.enabled`) | `setDetectionConfig` same path (per lens) | [Detection](../devices/cameras/detection.md) |
| `motion_detection` | camera, doorbell (child) | `MOTION_DETECTION` | `setDetectionConfig` with the sensitivity next to the position | [Detection](../devices/cameras/detection.md) |
| `person_detection` | camera, doorbell | `PERSON_DETECTION` (`people_detection.detection.enabled`) | `setPersonDetectionConfig` (per lens) | [Detection](../devices/cameras/detection.md) |
| `vehicle_detection` | camera, doorbell | `VEHICLE_DETECTION` | `setVehicleDetectionConfig` (per lens) | [Detection](../devices/cameras/detection.md) |
| `pet_detection` | camera, doorbell | `PET_DETECTION` | `setPetDetectionConfig` (per lens) | [Detection](../devices/cameras/detection.md) |
| `baby_cry_detection` | camera, doorbell | `BABY_CRY_DETECTION` (`sound_detection.bcd.enabled`) | `setBCDConfig` | [Detection](../devices/cameras/detection.md) |
| `bark_detection` | camera, doorbell | `BARK_DETECTION` | `setBarkDetectionConfig` | [Detection](../devices/cameras/detection.md) |
| `meow_detection` | camera, doorbell | `MEOW_DETECTION` | `setMeowDetectionConfig` | [Detection](../devices/cameras/detection.md) |
| `glass_break_detection` | camera, doorbell | `GLASS_DETECTION` | `setGlassDetectionConfig` | [Detection](../devices/cameras/detection.md) |
| `tamper_detection` | camera, doorbell | `TAMPER_DETECTION` (`tamper_detection.tamper_det.enabled`) | `setTamperDetectionConfig` (per lens) | [Detection](../devices/cameras/detection.md) |
| `line_crossing_detection` | camera, doorbell | `LINE_CROSSING_DETECTION` (`linecrossing_detection.detection.enabled`) | `setLinecrossingDetectionConfig` (per lens) | [Detection](../devices/cameras/detection.md) |
| `lens_distortion_correction` | camera, doorbell | `IMAGE` (`getLdc`, `image.switch.ldc`) | `setLdc` same path (per lens) | [Image and light](../devices/cameras/image-and-light.md) |
| `flip` | camera, doorbell (root) | `IMAGE` (`image.switch.flip_type`) | `setLdc` `image.switch.flip_type` (per lens) | [Image and light](../devices/cameras/image-and-light.md) |
| `flip` | camera, doorbell (child) | `ROTATION` (`getRotationStatus`, `image.switch.flip_type`) | `setRotationStatus` same path | [Image and light](../devices/cameras/image-and-light.md) |
| `recording` | camera, doorbell | `RECORD_PLAN` (`getRecordPlan`, `record_plan.chn1_channel.enabled`) | `setRecordPlan` same path | [Storage and recordings](../devices/cameras/storage-and-recordings.md) |
| `record_audio` | camera, doorbell | `AUDIO` (`audio_config.record_audio.enabled`) | `setRecordAudio` same path | [System](../devices/cameras/system.md) |
| `microphone` | camera, doorbell | `AUDIO` (`audio_config.microphone.mute`, reversed) | `setMicrophoneVolume` `audio_config.microphone.mute` | [System](../devices/cameras/system.md) |
| `noise_cancellation` | camera, doorbell | `AUDIO` (`audio_config.microphone.noise_cancelling`) | `setMicrophoneVolume` same path | [System](../devices/cameras/system.md) |
| `motion_tracking` | camera, doorbell (component `targetTrack`) | `TARGET_TRACK` (`getTargetTrackConfig`, `target_track.target_track_info.enabled`) | `setTargetTrackConfig` same path | [Pan and tilt](../devices/cameras/ptz.md) |
| `track_people`, `track_vehicles`, `track_pets` | camera, doorbell | `SMART_TRACK` (`getSmartTrackConfig`, `smart_track.smart_track_info.<people/vehicle/pet>_enabled`) | `setSmartTrackConfig` same path | [Pan and tilt](../devices/cameras/ptz.md) |
| `linked_tracking_people`, `linked_tracking_vehicles`, `linked_tracking_pets` | dual-lens camera whose `LINKAGE_CAPABILITY` lists the target | `LINKAGE_TARGETS` (`readLinkageTargetSetting`, `dual_cam_linkage.<target>_enabled`) | `modifyLinkageTargetSetting` `dual_cam_linkage.modify_linkage_target_setting.<target>_enabled` | [Pan and tilt](../devices/cameras/ptz.md) |
| `preset_patrol` | camera, doorbell (component `ptz`) | `PATROL` (`getPatrolAction`, `patrol.patrol.action`) | `setPatrolStatus` `patrol.set_patrol_status.value` | [Pan and tilt](../devices/cameras/ptz.md) |
| `auto_update` | camera, doorbell, camera hub (root) | `AUTO_UPGRADE` (`getFirmwareAutoUpgradeConfig`, `auto_upgrade.common.enabled`) | `setFirmwareAutoUpgradeConfig` `auto_upgrade.common = {enabled, random_range: 120}` | [System](../devices/cameras/system.md) |
| `auto_update` | smart hub, chime | `SMART_AUTO_UPDATE` (`get_auto_update_info`, `enable`) | `set_auto_update_info` with the whole object read | [Hubs](../devices/hubs.md), [Chimes](../devices/chimes.md) |
| `auto_reboot` | camera, doorbell, camera hub (root) | `REBOOT_SCHEDULE` (`timing_reboot.reboot.enabled`) | `setReboot` with the schedule kept | [System](../devices/cameras/system.md) |
| `alarm_trigger` (per alarm event type; `alarm_trigger_motion`, `alarm_trigger_person` for known types) | camera, doorbell | `ALERT_EVENT_TYPES` (`getAlertEventType`, `msg_alarm.msg_alarm_type`) | `setAlertEventType` with the whole list | [Alarm](../devices/cameras/alarm.md) |
| `doorbell_ring` (per paired doorbell) | chime | `CHIME_ALARMS` (`<mac>.on_off`) | `set_chime_alarm_configure` `{mac, on_off}` | [Chimes](../devices/chimes.md) |

### Updates

| Key | Kinds | Reads | Sends | Device document |
| --- | --- | --- | --- | --- |
| `firmware` (device class) | camera, doorbell, camera hub | `FIRMWARE_LATEST` (`getCloudConfig`, `cloud_config.upgrade_info`), `FIRMWARE_STATUS` (`getFirmwareUpdateStatus`) | `checkFirmwareVersionByCloud` `cloud_config.check_fw_version = "null"` daily; install: `startFirmwareUpgrade` `cloud_config.fw_download = "null"`, native `do` with the same content as a fallback | [System](../devices/cameras/system.md) |
| `firmware` (device class) | smart hub, sub-GHz (component `firmware`) | `SMART_LATEST_FW` (`get_latest_fw`, daily), `SMART_FW_DOWNLOAD` (`get_fw_download_state`, hourly) | install: `fw_download` | [Hubs](../devices/hubs.md), [Hub children](../devices/hub-children.md) |
| `firmware` (device class) | chime | `SMART_LATEST_FW` (`get_latest_fw`), `CHIME_FW_DOWNLOAD` (`get_fw_download_state`, every refresh) | none | [Chimes](../devices/chimes.md) |

## Feature status

| Feature | Status |
| --- | --- |
| KLAP transport | Implemented |
| AES transport with RSA key exchange (smart hubs on older firmware) | Implemented |
| Camera passthrough transport (digest login and plain-hash login) | Implemented |
| TPAP transport (SPAKE2+, AES-128-CCM) for cameras and camera hubs | Implemented |
| TPAP transport for smart hubs | Partially implemented: only the account password as passcode kind (`pake` 2), with the credential forms `_smart_credential` knows (account and password joined without extra derivation, the password unchanged for `password_shadow` `passwd_id` 4, the shadow forms of the cameras otherwise), and only the `aes_128_ccm` cipher; a device whose transport security asks for a certificate check (`tls` other than 0 or 1) is refused |
| XOR protocol of the first Kasa generation | Not implemented: refused by the probe |
| UDP discovery probe with legacy probe, HTTP fallback, scheme change detection and re-probe | Implemented |
| Priority gate, batched requests, batch fallback and re-arming, hub relay, paged child lists, refusal backoff | Implemented |
| Media session: snapshot, thumbnail, recording download, talk | Implemented |
| Live video of a mains powered camera or doorbell through a relay: one session with the device per stream, WebRTC with the sound, HLS, recordings and stills | Implemented |
| Live video of battery devices and hub children | Not implemented: they serve no RTSP |
| Media session live preview (`async_live`) | Partially implemented: present in the client, not used by the Home Assistant layer, which plays live video over RTSP |
| Recording listing and playback through the media browser | Implemented |
| ONVIF clock reading and setting | Implemented |
| ONVIF pull-point detection events | Implemented |
| Ring announcements on UDP 20005 | Implemented |
| Config flow: manual, DHCP discovery, discovery of the cameras a hub lists, reauthentication, reconfiguration, options | Implemented |
| Search of the network for the cameras and doorbells a hub lists apart, and offer of the other cameras, doorbells, chimes and hubs that answer (broadcast, and sweep of the /24 network of a hub no broadcast reaches) | Implemented, over IPv4 |
| Camera hub children (cameras and doorbells) | Implemented |
| Smart hubs (H100, H110, KH100) and sub-GHz children of smart and camera hubs: state, settings, valves, trigger log events | Implemented |
| Pairing and unpairing of hub children from Home Assistant | Implemented |
| Children appearing and disappearing without a reload | Implemented |
| Cameras and doorbells a camera hub lists apart (`getGeneralDeviceList`) | Partially implemented: a device each with three settings as binary sensors, disabled by default; no still, stream, event, control or recordings through the hub. Set up on its own, the same device gets all of these |
| One device per product, whichever entries reach or list it, with the same registry id for life: own entry added, disabled, enabled, removed or out of reach, hub disabled, removed or replaced, two hubs listing it, product paired again | Implemented |
| Relayed takeover: a paired camera its own entry cannot reach is shown through its hub until that entry connects | Implemented for the child list; a hub relays nothing to a camera it lists apart |
| Reload of the entry after a new firmware of the device reached directly | Implemented |
| Hybrid doorbell kept always on by its wiring (`power` or `power_mode` containing `ALWAYS`): streamed and read like a mains powered device, entry reloaded when it changes power source | Implemented |
| Ring port shared with other programs of the host (`SO_REUSEPORT`) | Implemented |
| Refusal to delete a device a hub still lists or that stands for an entry, with an explicit message | Implemented |
| Hand-over of the devices of a removed entry, also at the next start when Home Assistant stopped before it stored the removal in full | Implemented |
| Another device at the address of an entry recognised at setup, at each refresh and before a write or a read asked for at once on a session not vouched for: nothing is written to it, nothing it answers is taken for the device, and none of its images is shown | Implemented |
| Infrared functions of the H110 | Not implemented ([IR hubs](../devices/ir-hubs.md)) |
| Firmware installation | Partially implemented: installed on camera-dialect devices, smart hubs and their sub-GHz devices; a chime only reports the offered version and download progress |
| Entity actions `save_preset`, `delete_preset`, `set_record_plan` | Implemented |
| Clock synchronisation option and button (cameras over ONVIF, smart hubs over the control channel) | Implemented |
| Repair issues: ONVIF failures, another client of the detections, third-party compatibility, login scheme, logins suspended, device unreachable, memory card, detection sensors left disabled (with a fix flow) | Implemented |
| Diagnostics with redaction | Implemented |
| Automation conditions and triggers of its own | Not implemented (none are needed; `quality_scale.yaml` marks `docs-conditions` and `docs-triggers` exempt) |

## Unconfirmed points

- Unconfirmed: which ONVIF topics each firmware actually sends. `ONVIF_TOPICS` in `client/onvif.py` also maps `tns1:RuleEngine/MyRuleDetector/*` and `tns1:UserAlarm/IVA/HumanShapeDetect`, which no Tapo firmware is established to send, and the detector topics of the rule engine the table does not list take the vendor items of the smart detections. A capture of `PullMessages` answers from cameras with each detection enabled would confirm or remove them.
- Unconfirmed: on models other than the C325WB, whether the end of a vehicle or pet detection is ever sent (the 60 s safety end covers its absence), on models other than the C210 and the C260, whether a pull is held and closed without an answer, and on models other than the C260, whether the messages are shared out between the clients and a detection is repeated while it lasts (see [events](../protocols/events.md#behaviour-and-quirks)).
- Unconfirmed: whether a KLAP device wraps its signed 32-bit request counter around at 2^31. The client ends the session before; a long-running session capture would tell.
- Unconfirmed: the DHCP host names of the smart hubs, which the DHCP matchers of `manifest.json` take to start with `h1` (H100, H110, from the MAC ranges `3C:52:A1`, `9C:A2:F4` and `18:69:45`) and with `kh1` (KH100, from `F0:A7:31`, `A8:42:A1` and `0C:EF:15`); the vendor holds many more ranges than these six.
- Unconfirmed: the identification over HTTP when UDP discovery stays silent: that a 200 answer of the wrong size (an HTML page) to the first KLAP handshake always means firmware that moved to the SPAKE2+ login; that every AES device identified over HTTP takes login version 2; that a camera without the SPAKE2+ login answers the discover request with `-40210` rather than an offer.
- Unconfirmed: the form of the password the SPAKE2+ login of the H100 asks for on firmware 1.7.10 (`passwd_id` 2 expected, as on the KH100 on 1.8.0), and the port of that login on the H100 and on the H110 on firmware 1.5.4 (80 expected). The client refuses a form of the password it does not know and channel ciphers other than `aes_128_ccm`, which these three hubs take.
- Unconfirmed: whether a smart hub takes relays to several paired devices in one outer `multipleRequest`; the client tries, then falls back to one request per child. A P316M power strip refuses each relay of such a batch with `-1001`.
- Unconfirmed: the trigger log event names of a temperature and humidity sensor other than `tooDry`, the one of a low temperature (`tooCold` or `tempTooCool`) and the one of a high temperature above all: an entry of an unknown name fires nothing.
- Unconfirmed: whether a camera that does not know the `manual_alarm` form of the manual alarm order, which the camera siren tries first, refuses it rather than taking it without sounding, and the models that take that order without the `manualAlarm` component.
- Unconfirmed: the value that mutes the siren of a camera hub (a volume of 0 is refused locally).
- Unconfirmed: these writes on real devices: the LED of the S210 and S220 (`set_led_off`, or `set_device_info` with `led_off`), the two ends of the set point range of the KE valves (5 and 30 °C, which every valve seen holds) and its bounds in °F (41 to 86), `set_temperature_unit` relayed by an H200, `set_device_time` on a smart hub, `device_reboot` relayed to a sub-GHz device.
- Unconfirmed: the meaning of `next_schedule_time` of the KE valves, the members of boost and hold on the KE110, whether their `*_remain_time` (epoch times, in the past while no boost or hold runs) are the ends of a running boost or hold, and summer mode on a KE110, on version 1 of `shutdown_mode` and together with frost protection (a KE100 on firmware 2.15.0 shows it as `shutdown` in `trv_states`).
- Unconfirmed: radiator valves, S210 and S220 switches paired with an H110, and the child list of an H500 holding a camera.
- Unconfirmed: the list of cameras a camera hub lists apart (`getGeneralDeviceList`) on an H500, its members, their types and meaning (the three binary sensors of these cameras among them), whether its entries tell anything of the reach of a camera, and whether a hub relays anything to such a camera, all seen on firmware 1.3.20 only. One H500 on 1.3.18 refused the read as a method it does not support.
- Unconfirmed: that a camera hub lists a camera apart (`getGeneralDeviceList`) under the identifier the camera reports in its own identity, as an H200 does in its child list. The integration then recognises the product of an entry even when the listed MAC address tells nothing apart, such as the address of the hub; without it, such a camera has two devices, one per entry. No list seen held the MAC address of the hub.
- Unconfirmed: whether a hub gives a camera, a doorbell or a sub-GHz device paired again the device id it had, and whether two entries of one list ever name one product. Both are handled (see [Identity and keys](#identity-and-keys)).
- Unconfirmed: that the cameras and doorbells a hub lists apart answer the discovery datagram sent to a broadcast address while they are attached to it, as battery cameras on their own do even asleep. A capture of the answers with the camera attached to the hub would tell.
- Unconfirmed: whether a hub that refuses `getGeneralDeviceList` answers it later.
- Unconfirmed: how a hub takes the devices its pairing search found, sent back as `scan_add` builds them, and which device families a camera hub searches beyond the categories it lists as accepted (`ipcamera`, `subg.trigger` and `subg.plugswitch` on an H500 1.3.18).
- Unconfirmed: how soon a hub reports a paired device out of reach: sensors without battery stayed `online` on an H100 for more than two hours (T310) and for at least 13 (T100).
- Unconfirmed: per camera model, whether ONVIF sets the clock (it does with the camera account on the C100, C101, C120, C200, C210, C211, C220, C225, C320WS, C500 and D225, some firmware refusing it during February), whether it then stops applying daylight saving time until it restarts (a C200 hardware 3.0 does, a C225 and a C220 hardware 1.0 do not, and the C320WS may differ from one another), and whether the clock read in UTC during daylight saving time is right (it is on a C210).
