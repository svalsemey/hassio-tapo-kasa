[![Marketplace Custom](https://img.shields.io/badge/Marketplace-Custom-orange?style=flat&logo=homeassistant&logoSize=auto)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=svalsemey&repository=hassio-tapo-kasa&category=integration)
[![Validate](https://github.com/svalsemey/hassio-tapo-kasa/actions/workflows/validate.yml/badge.svg)](https://github.com/svalsemey/hassio-tapo-kasa/actions/workflows/validate.yml)
[![Total Downloads](https://img.shields.io/github/downloads/svalsemey/hassio-tapo-kasa/total.svg)](https://github.com/svalsemey/hassio-tapo-kasa/releases)
[![Latest Release Downloads](https://img.shields.io/github/downloads/svalsemey/hassio-tapo-kasa/latest/total.svg)](https://github.com/svalsemey/hassio-tapo-kasa/releases/latest)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-orange?logo=buy-me-a-coffee)](https://www.buymeacoffee.com/sebastien_valsemey)

# Tapo / Kasa for Home Assistant

Control your TP-Link Tapo cameras, video doorbells, chimes and hubs from Home Assistant, and your Kasa hubs too. The sensors, buttons, switches and radiator valves paired with a hub come with it.

Everything happens on your local network, without the TP-Link cloud.

> Community project — not affiliated with or endorsed by TP-Link.

Check the [requirements](#requirements) first.

<!-- ha-marketplace:exclude-start -->
Then follow these two steps, explained under [Installation](#installation) and [Configuration](#configuration):

1. Install **Tapo / Kasa** from the Marketplace and restart Home Assistant: [![Open your Home Assistant instance and open the repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=svalsemey&repository=hassio-tapo-kasa&category=integration)
2. Add your first device: [![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=tapo_kasa)
<!-- ha-marketplace:exclude-end -->

## Use cases

- Show your cameras live on your dashboards, and record clips.
- React to a person in the driveway, a vehicle, a pet, or a package left at the door.
- Get a picture on your phone when someone rings the doorbell, and greet the visitor with a message played by its speaker.
- Control the lights of a room with a Tapo button or remote dimmer, without wiring.
- Be warned at once of a water leak or a door left open, and sound the siren of the hub.
- Heat each room according to your schedules and to who is at home.
- Mask the indoor cameras while you are at home, and unmask them when everybody leaves.
- Point a camera at the gate when it opens.
- Watch the recordings of the memory cards from the media browser.

Ready-to-use automations are in [Examples](#examples).

## Features

- **Local only.** The integration never contacts the TP-Link cloud. Your password is only sent to the device.
- **Video and detections.** On mains power, live video of each lens in high and standard definition, and detections of motion, people, vehicles, pets, packages and more. On battery, still pictures.
- **Camera controls.** Pan and tilt with presets and patrols, speaker, siren, lamps, privacy mode, detection and image settings.
- **Recordings.** Browse the memory card from the media browser, and set its recording schedule.
- **Hubs and what is paired with them.** Home Assistant shows your sensors, buttons, switches and radiator valves, and can pair or unpair them.
- **Events you can trust.** A press, turn or alert of a device paired with a hub never fires twice, and is never replayed after a restart.
- **One device per product.** A camera paired with a hub and also added on its own shows only once. It keeps its name and area when it goes from one to the other ([details](docs/guide/configuration.md#a-camera-added-on-its-own-and-through-its-hub)).
- **Found automatically.** New devices are discovered on your network, the cameras of your hub included. A device that changes address is followed.
- **Firmware updates.** Install them from Home Assistant and follow their progress.
- **Repairs that explain.** When a device needs your attention, Home Assistant tells what happens and what to do.
- **Diagnostics you can share.** Passwords, addresses, identifiers, names and location are masked.
- **Quality.** The integration meets every rule of the Home Assistant quality scale up to Platinum, and is tested every night against answers captured from real devices ([how it is tested](docs/guide/test-status.md)).

Everything in detail: [user guide and technical reference](docs/README.md).

## Supported devices

Every model of a type below is expected to work the same way.

- **Supported**: the integration handles it. How it communicates is known from a real device, or from released software that people use with it.
- **Untested**: the integration handles it, but nobody has published how it communicates or tried it on a real device yet. Your reports are welcome.
- **Not yet supported**: see [Unsupported devices](#unsupported-devices).

| Device reached directly | Example models | Status |
|---|---|---|
| Fixed cameras | C100, C110, C120, C310, C320WS | Supported |
| Pan and tilt cameras | C200, C210, C220, C225, C500, C510W, C520WS, TC70 | Supported |
| Dual-lens cameras | C246D, C545D, C575D | Untested |
| Floodlight and spotlight cameras | C720, TC55, C325WB, TC40 | Supported |
| Battery and solar cameras | C402, C410, C425, C460 | Supported |
| Wired doorbells | D130 | Supported |
| Battery and hybrid doorbells | TD21, D205, D225, D235 | Supported |
| Camera hubs | H200, H500 | Supported, see [Cameras paired with a hub](#cameras-paired-with-a-hub) |
| Smart hubs | H100, KH100 | Supported |
| Smart hub with infrared | H110 | Supported, except its infrared remotes |
| Chimes | D100C | Supported |
| Other camera, doorbell and hub models | C121, C230, C235WB, C411, C51A, C530W, C560WS, C615F, C840, TC46, TC71, TC90, D210, D260, TD20, TD25, H110C | Untested |

| Device paired with a hub | Example models | Status |
|---|---|---|
| Battery cameras and doorbells an H200 relays by radio | C420, D230 | Supported |
| Other battery cameras an H200 relays by radio | C400 | Untested |
| Motion sensors | T100 | Supported |
| Contact sensors | T110 | Supported |
| Water leak sensors | T300 | Supported |
| Temperature and humidity sensors | T310, T315 | Supported |
| Buttons and remote dimmers | S200B, S200D | Supported |
| Battery light switches | S210, S220 | Supported |
| Radiator valves | KE100, KE110 | Supported |
| Sensors, buttons and switches paired with a camera hub (H200, H500) | T110, T310, S200B | Supported, except buttons and switches paired with an H500: still to confirm |
| Other devices of the same radio | | Untested: they get the entities every paired device has |

More about devices:

- [What each type of device gets](docs/guide/devices.md)
- [Every known model](docs/devices/README.md#catalogue-of-models)
- [What is still to confirm on real devices](docs/guide/test-status.md#behaviours-not-confirmed-on-real-devices)

## Unsupported devices

Support for more types of devices will be added over time.

| Device type | Example models | What to know |
|---|---|---|
| Plugs and power strips | P100, P110, P300, HS100, HS300, KP115 | Use the [TP-Link Smart Home](https://www.home-assistant.io/integrations/tplink/) integration of Home Assistant |
| Bulbs and light strips | L530, L900, KL130 | Use the TP-Link Smart Home integration |
| Wi-Fi wall switches, dimmers and fan controls | S500, S505D, HS200, KS220, KS240 | Use the TP-Link Smart Home integration |
| Infrared remotes stored in an H110 | | Only listed in the diagnostics of the hub |
| Smart locks | DL100, DL110, DL130 | Their local control needs a key issued by the TP-Link cloud |
| Robot vacuums | RV30 Max, RV20 Max Plus | |
| First-generation Kasa devices | EC60, KC100, KC200 | |
| Kasa cameras and video doorbell | KC401, KC420WS, KD110 | They use another video stream |
| Kasa hub and its cameras | KH300, KC300 | They speak another protocol |

## Requirements

- **Home Assistant** 2026.11.0 or later.
- **The same local network** for Home Assistant and the device ([ports used](docs/guide/configuration.md#network-ports)).
- **Your TP-Link account**: the password you sign in to the Tapo app with. A chime or a smart hub without cameras (H100, H110, KH100) also needs its email address.
- **FFmpeg**, for the speaker and the recordings. It comes with Home Assistant OS and the container image; install it yourself on a Home Assistant Core installation.

### Third-Party Compatibility

Cameras, doorbells and hubs with a recent firmware refuse Home Assistant until you allow it in the Tapo app. Once is enough for all your devices:

1. Open **Me → Third-Party Services** (**Me → Tapo Lab** in older versions).
2. Turn on **Third-Party Compatibility**.

### Camera account

A camera or doorbell on mains power needs a second account for its live video, its detections and the setting of its clock. It is separate from your TP-Link account, and everything else works without it.

Create it in the Tapo app, for each camera:

1. Open the settings of the camera.
2. Go to **Advanced settings → Camera account**.
3. Choose a username and a password. They may be the same for all your cameras.

<!-- ha-marketplace:exclude-start -->
## Installation

### Marketplace

The integration is not in the default catalogue of the Marketplace yet, so you add it with its link.

1. Open it in the Marketplace: [![Open your Home Assistant instance and open the repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=svalsemey&repository=hassio-tapo-kasa&category=integration)
2. If the Marketplace asks for a GitHub account (free), open the page it links to and enter the code it shows. Then open the link above again.
3. Install **Tapo / Kasa**, then restart Home Assistant.

If the link does not work, go to **Settings → Marketplace** and select **Add from link**. Enter `https://github.com/svalsemey/hassio-tapo-kasa` and select the type **Integration**.

If you have no GitHub account, use the manual installation.

### Manual

1. Download `tapo_kasa.zip` from the [latest release](https://github.com/svalsemey/hassio-tapo-kasa/releases/latest).
2. In the configuration folder of Home Assistant, the one that holds `configuration.yaml`, create the folder `custom_components/tapo_kasa`.
3. Unpack the file into it: `manifest.json` must be directly in that folder.
4. Restart Home Assistant.

### Updating

1. Make a backup, under **Settings → System → Backups**.
2. Install the new version from the Marketplace, which offers it while your GitHub account is connected. For a manual installation, empty the folder `custom_components/tapo_kasa`, then unpack the new file into it.
3. Restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Configuration

### Coming from Tapo: Cameras Control

Your devices and automations are not migrated. A device accepts only a few connections at a time, so for each device, hubs included:

1. Remove it from the other integration.
2. Add it here.

Some features have no equivalent, such as the sound detection sensor and two-way audio: see [what is not offered](docs/guide/limitations.md#features-not-offered) and [how to move a device](docs/guide/configuration.md#moving-a-device-from-another-integration).

### Adding a device

If you have a hub, start with it. Its sensors, buttons, switches and valves come with it, and some of its cameras too ([which ones](#cameras-paired-with-a-hub)). Then repeat these steps for each other camera, doorbell and chime.

1. Start here: [![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=tapo_kasa) or select **Settings → Devices & services → Add integration → Tapo / Kasa**.
2. If Home Assistant lists devices it found, pick yours and go to step 4. To enter an address instead, select **Set up another instance of Tapo / Kasa**, the last line.
3. In **Host**, enter the IP address of the device, and leave **Port** empty. To find the address in the Tapo app, open the device, then the gear icon, then **Device Info**.
4. Enter the **password** of your TP-Link account. A chime or a smart hub without cameras also asks for its email, written exactly as in the Tapo app.
5. For a camera or doorbell on mains power, enter its [camera account](#camera-account). Leave it empty to do without live video and detections, and add it later if you want.

> Check your password before you submit it. After a few wrong ones, the device refuses every login for about 30 minutes.

Home Assistant also finds devices by itself and shows them under *Discovered*, in **Settings → Devices & services** ([details](docs/guide/configuration.md#automatic-discovery)).

### Cameras paired with a hub

- **Battery cameras an H200 reaches by radio**, such as the C420 or the D230, come with the hub: there is nothing to add.
- **Cameras of an H500, and Wi-Fi cameras that record on an H200** (firmware 1.6 or later), are added one by one. Until then their devices look empty, because the hub gives very little about them.

The hub looks for the cameras to add on your network, and offers them under *Discovered*. For each one:

1. Select **Add**, then confirm.
2. If **Check the device first** shows, compare the IP address with the one in the Tapo app. If they differ, close the window and add the camera with the address of the Tapo app.
3. Enter the password of your TP-Link account, then, for a camera on mains power, its [camera account](#camera-account).

It stays the same device, now with everything the camera offers.

A battery camera can take half an hour to be offered. If a camera is still missing, add it with its IP address: the result is the same ([possible causes](docs/guide/troubleshooting.md#a-camera-the-hub-lists-is-not-offered)).

### Options

In **Settings → Devices & services → Tapo / Kasa**, select **⚙ Configure** next to a smart hub, or next to a camera or doorbell that has its [camera account](#camera-account):

- **Synchronize the clock**: Home Assistant checks the clock of the device every hour and sets it when it is off. This is for a device kept off the internet.

More in the [options of the user guide](docs/guide/configuration.md#options).

### Changing or removing a device

- **Change the address, or add or change the camera account**: in **Settings → Devices & services → Tapo / Kasa**, select **⋮ → Reconfigure** next to the device.
- **Your TP-Link password changed**: Home Assistant asks for the new one by itself.
- **Pair a device with a hub**: put the device in pairing mode, then press the *Pair new device* button of the hub ([details](docs/guide/configuration.md#pairing-and-unpairing)).
- **Unpair a sensor, button, switch or valve**: [enable](#entities) its *Unpair device* button, then press it. The hub forgets the device, which leaves Home Assistant at once.
- **Delete a camera or doorbell of a hub**: remove it from the hub in the Tapo app first. Until then, Home Assistant refuses and tells what to do ([details](docs/guide/configuration.md#deleting-a-device)).

## Entities

Each device gets an entity for each thing it reports or lets you control. Some are disabled by default. To enable one:

1. Open the page of its device and select **+… disabled entities**.
2. Open the entity, then its settings (gear icon).
3. Turn **Enabled** on. The entity shows after about half a minute.

| Device type | What you get |
|---|---|
| Cameras and doorbells on mains power | Still pictures, speaker, privacy mode, siren, lamps, pan and tilt, settings, recordings, firmware updates. With the camera account: live video, detections, clock synchronisation |
| Doorbells on mains power | The same as the row above, plus the ring, package detection and quick responses |
| Battery cameras and doorbells | Still pictures, speaker, settings, lamps, siren, recordings, firmware updates, and the ring of a doorbell |
| Cameras to add on their own (H500, H200), until you do | Three diagnostic sensors, disabled by default |
| Camera hubs | Siren, storage, settings, firmware updates, pairing |
| Smart hubs | Siren, status LED, clock, firmware updates, pairing |
| Chimes | Ring on demand, ringtone, volume and duration for each paired doorbell, firmware versions |
| Motion, contact and water leak sensors | Their state and their events |
| Temperature and humidity sensors | Temperature, humidity, comfort state, warnings and events |
| Buttons and remote dimmers | Single and double presses, and the turns of the dial, as events |
| Battery light switches | One switch for each light it controls, its status LED, its usage time, press events |
| Radiator valves | A thermostat, temperature offset, child lock, valve state |
| Everything paired with a hub, except cameras and doorbells | Battery, signal, firmware updates, restart and unpair buttons |

The recordings are in **Media → Tapo / Kasa**, by device and by day.

The full list, with what is disabled by default: [entities in the user guide](docs/guide/entities.md).

## Actions

Your devices use the standard actions of Home Assistant, such as `climate.set_temperature` for a valve or `siren.turn_on` for a hub.

The integration adds three actions for its cameras ([fields and rules](docs/guide/entities.md#actions)):

- `tapo_kasa.save_preset`: saves the current position of a pan and tilt camera as a preset.
- `tapo_kasa.delete_preset`: deletes a preset.
- `tapo_kasa.set_record_plan`: turns recording to the memory card on or off, and sets the hours recorded on each day of the week.

## Examples

To use an example:

1. In **Settings → Automations & scenes**, create a new automation.
2. Open the **⋮** menu, select **Edit in YAML**, and replace the text there with the example.
3. Replace the entity IDs, such as `camera.front_door`, with yours. They are listed in **Settings → Devices & services → Entities**.
4. Replace `notify.mobile_app_my_phone` with the action of your phone, which starts with `notify.mobile_app`.

The examples use a doorbell named *Front door*, a hub named *Hallway hub*, a water leak sensor named *Laundry leak*, a camera named *Living room camera*, and a phone with the Companion app named *My phone*.

### Notify when someone rings the doorbell

Get a notification with a picture of the door as soon as someone presses the doorbell button.

- **Trigger**: *Front door Doorbell* receives an event
- **Condition**: the event is a ring
- **Action**: Notifications: Send a notification via mobile_app_my_phone, with the picture of *Front door*

The picture stays private: it is never saved in a public folder.

<details>
<summary>Example YAML configuration</summary>

```yaml
alias: "Notify when someone rings the doorbell"
triggers:
  - trigger: state
    entity_id: event.front_door_doorbell
    not_from: unavailable
    not_to: unavailable
conditions:
  - condition: template
    value_template: >-
      {{ trigger.from_state is not none
         and trigger.to_state.attributes.event_type == 'ring' }}
actions:
  - action: notify.mobile_app_my_phone
    data:
      title: "Front door"
      message: "Someone rang the doorbell."
      data:
        image: /api/camera_proxy/camera.front_door
```

</details>

### Warn of a water leak

Send a notification and sound the siren of the hub for a minute as soon as the leak sensor detects water.

- **Trigger**: *Laundry leak* turns on
- **Actions**: Notifications: Send a notification via mobile_app_my_phone; Siren: Turn on *Hallway hub Siren* for 60 seconds

<details>
<summary>Example YAML configuration</summary>

```yaml
alias: "Warn of a water leak"
triggers:
  - trigger: state
    entity_id: binary_sensor.laundry_leak
    from: "off"
    to: "on"
actions:
  - action: notify.mobile_app_my_phone
    data:
      title: "Water leak"
      message: "Water is detected in the laundry."
  - action: siren.turn_on
    target:
      entity_id: siren.hallway_hub_siren
    data:
      duration: 60
```

</details>

### Mask the indoor camera while someone is home

Switch privacy mode on while at least one person of the household is at home, and off when everybody has left.

- **Trigger**: the number of persons in the *Home* zone changes
- **Action**: if someone is home, turn *Living room camera Privacy mode* on; otherwise, turn it off

<details>
<summary>Example YAML configuration</summary>

```yaml
alias: "Mask the indoor camera while someone is home"
triggers:
  - trigger: state
    entity_id: zone.home
actions:
  - if:
      - condition: numeric_state
        entity_id: zone.home
        above: 0
    then:
      - action: switch.turn_on
        target:
          entity_id: switch.living_room_camera_privacy_mode
    else:
      - action: switch.turn_off
        target:
          entity_id: switch.living_room_camera_privacy_mode
```

</details>

More examples in the user guide:

- [Control a light with a remote dimmer](docs/guide/examples.md#control-a-light-with-a-remote-dimmer)
- [Heat the office on working days](docs/guide/examples.md#heat-the-office-on-working-days)
- [Record a clip when a person is detected](docs/guide/examples.md#record-a-clip-when-a-person-is-detected)
- [Record continuously while the house is empty](docs/guide/examples.md#record-continuously-while-the-house-is-empty)
- [Look at the gate when it opens](docs/guide/examples.md#look-at-the-gate-when-it-opens)
- [Greet visitors through the camera speaker](docs/guide/examples.md#greet-visitors-through-the-camera-speaker)

## Data updates

- **Cameras, doorbells and chimes on mains power** are read every 30 seconds.
- **Battery cameras and doorbells** are read every 10 minutes, so that they can sleep.
- **Sensors, buttons, switches and valves** are read through their hub, every 5 seconds.
- **Detections** arrive as they happen, with the camera account.
- **Doorbell rings** should arrive as they happen while a chime or a hub is paired with the doorbell. Without one, expect to miss them.

These intervals cannot be changed, but an automation can [refresh a device on your own schedule](docs/guide/data-updates.md#refresh-on-your-own-schedule). Every rule is in [Data updates](docs/guide/data-updates.md).

## Known limitations

- Battery cameras and doorbells have no live video and no detections, only still pictures.
- Never treat a doorbell ring as a proof that someone is at the door. It can be missed, mostly without a paired chime or hub.
- There is no two-way audio. The speaker plays one sound at a time.
- Cameras accept only a few video streams at once, the Tapo app included. Home Assistant takes one per camera entity, however many screens show it.
- Some cameras give each detection to a single receiver. Use their detection sensors in one Home Assistant only, and not beside a video recorder that receives them too.
- Live video has sound when your browser can play it directly. Otherwise it is silent and runs about two seconds behind.
- Recordings made by Home Assistant have no sound.
- The recordings an H500 keeps for its cameras are only shown in the Tapo app. The same goes for the Wi-Fi cameras that record on an H200.
- Set up each device in one integration only. TP-Link Smart Home also discovers Tapo cameras, doorbells and hubs: ignore them there.
- Summer mode, schedules, boost and hold of the radiator valves are set in the Tapo app. A schedule left on there keeps changing the temperature you set in Home Assistant.
- The firmware of a chime cannot be installed from Home Assistant.

More in [Known limitations](docs/guide/limitations.md) and in the [test status](docs/guide/test-status.md).

## Security and privacy

- The integration never contacts the TP-Link cloud. To look for new firmware, the device itself contacts TP-Link once a day: disable its firmware entity to stop this.
- When the setup asks you to check the address of a device, do it before you enter your password. Another device on your network could pretend to be yours.
- Your TP-Link password, your email address for a chime or a smart hub, and the camera accounts are stored in Home Assistant, and so in your backups.
- Live video and detections are not encrypted: keep your devices on a network you trust, and never open their ports to the internet.
- The video players of Home Assistant never receive the camera account. They get an address that only works on the machine that runs Home Assistant, and changes at each start.
- Passwords never appear in the logs, and the diagnostics mask personal data.
- Only logged-in users can watch the recordings.

More in [Security and privacy](docs/guide/security-and-privacy.md).

## Troubleshooting

**The device cannot be added.** Check its address, and that no firewall or separate network blocks its [ports](docs/guide/configuration.md#network-ports). If the message says that it is not supported, check the [supported devices](#supported-devices) and update its firmware in the Tapo app.

**The password is refused.** Use the password of your TP-Link account, not the one of the camera account. For a chime or a smart hub without cameras, the email must be written exactly as in the Tapo app. Also check that [Third-Party Compatibility](#third-party-compatibility) is on.

**The device turns local applications away.** Turn [Third-Party Compatibility](#third-party-compatibility) on, or off and on again, while the device is online. Restart the device if it still refuses.

**Logins are suspended.** Wait for the time shown, about 30 minutes, then try again. A device you already added is tried again by itself. Make sure that no other app uses an old password.

**A camera of your hub is not offered.** Add it with its IP address. If you ignored it earlier, select **Show ignored integrations** in the menu of **Settings → Devices & services**, then **Stop ignoring**.

**A camera of your hub looks empty.** This is normal for a Wi-Fi camera until you [add it on its own](#cameras-paired-with-a-hub).

**The device at this address is not the one of this entry.** Another device took its IP address. Select **⋮ → Reconfigure**, enter the new address, and give the device a fixed address in your router.

**There is no live video.** Battery cameras have none. For the others, check the [camera account](#camera-account) in the Tapo app, then enter it in Home Assistant with **⋮ → Reconfigure**.

**The live video freezes or stops.** Something else is probably watching the camera. Close the Tapo app, and any recorder or other integration that shows this camera.

**The live video has no sound.** Your browser could not play the video directly, so Home Assistant used its other player, which leaves the sound out. This is common away from home, and with the 4K video of some cameras. Try the *SD stream* camera: [enable](#entities) it first, since it is disabled by default.

**Detections arrive late, are missed or stay on.** Something else probably receives them too, such as another Home Assistant, an integration or a video recorder. Keep only one of them ([details](docs/guide/troubleshooting.md#detections)).

**A detection sensor shows *Unknown*.** The detection is turned off. Turn on its switch on the page of the device, such as *Motion detection* for the *Motion* sensor.

**A detection is turned on, but its sensor does not show.** The sensor is disabled. Open the repair in **Settings → System → Repairs** and select **Enable these sensors**. Without a repair, [enable](#entities) the sensor yourself.

**Doorbell rings do not arrive.** Pair a chime or a hub with the doorbell in the Tapo app. You can unplug the chime afterwards. Also check that no firewall blocks UDP port 20005 ([other causes](docs/guide/troubleshooting.md#doorbell-rings)).

**A sensor or light switch gives no event.** [Enable](#entities) its event entity, which is disabled by default.

**A button gives no event.** Paired with an H200 or an H500, some buttons give none ([details](docs/guide/limitations.md#events-of-paired-devices)).

**Some controls are unavailable.** Pan and tilt stop while privacy mode is on, and the format button needs a memory card.

**A repair is shown.** Open it in **Settings → System → Repairs**: it tells what happens and what to do.

Every message and its solution: [Troubleshooting](docs/guide/troubleshooting.md).

### Reporting a problem

1. Go to **Settings → Devices & services → Tapo / Kasa**.
2. Open the **⋮** menu of the device and select **Download diagnostics**. This also works when the device fails to start.
3. Review the file, then attach it to a [new issue](https://github.com/svalsemey/hassio-tapo-kasa/issues/new/choose).

You can also [help confirm what is still untested](docs/guide/test-status.md#helping-confirm-device-behaviours).

## Removal

1. Go to **Settings → Devices & services → Tapo / Kasa**.
2. Open the **⋮** menu of the device and select **Delete**. For a hub, what is paired with it goes too, except the cameras and doorbells you also added on their own.
3. To remove the integration itself, uninstall it from the Marketplace, or delete the folder `custom_components/tapo_kasa`. Then restart Home Assistant.

Nothing is changed on the device. A camera that is also paired with a hub stays, shown through the hub ([details](docs/guide/configuration.md#removing-an-entry)).

## Translations

The interface is available in 27 languages: Arabic, Chinese (Simplified), Czech, Danish, Dutch, English, Finnish, French, German, Greek, Hebrew, Hindi, Hungarian, Italian, Japanese, Korean, Norwegian Bokmål, Polish, Portuguese, Romanian, Russian, Slovak, Slovenian, Spanish, Swedish, Turkish and Ukrainian. They cover the setup and the options, the errors, the repair issues, the actions, and the names and states of the entities. Corrections are welcome; see [CONTRIBUTING.md](./CONTRIBUTING.md).

## Credits

- [Tapo: Cameras Control](https://github.com/JurajNyiri/HomeAssistant-Tapo-Control) by JurajNyiri (Apache-2.0) and the library it relies on, [pytapo](https://github.com/JurajNyiri/pytapo) (MIT), together with the research of their contributors, were the sources of the knowledge of the protocol of the cameras. This integration is written independently: no code of them is reused.
- The [TP-Link Smart Home integration](https://www.home-assistant.io/integrations/tplink/) of Home Assistant (Apache-2.0), [home-assistant-tapo-p100](https://github.com/petretiandrea/home-assistant-tapo-p100) by petretiandrea (MIT) and the [tapo](https://github.com/mihai-dinculescu/tapo) library by mihai-dinculescu (MIT), together with the reports of their users, documented the hubs and the devices paired with them. No code of them is reused either.
- The Tapo icon and logo in the `brand` folder of the integration come from the [Home Assistant brands repository](https://github.com/home-assistant/brands).
- The Home Assistant community and reviewers.

## License

MIT — see [LICENSE](./LICENSE). Tapo, Kasa and TP-Link are trademarks of their owner. This project is not affiliated with or endorsed by TP-Link.
