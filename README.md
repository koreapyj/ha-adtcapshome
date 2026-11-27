# ADT Caps Home for Home Assistant

A custom integration that connects ADT Caps Home (SK shieldus Door Guard) to Home Assistant. It needs no extra container or MQTT broker, and state changes arrive through the service's real-time push events.

This is an unofficial integration and is not affiliated with SK shieldus. It relies on the private API used by the web app, so it may stop working without notice when the service changes.

## Features

| Entity | Description |
|---|---|
| Alarm panel (`alarm_control_panel`) | Security state, arm away and disarm |
| Door sensor (`binary_sensor`) | Open/closed per zone |
| Doorcam event (`event`) | Motion detected, recording saved, and so on |
| Last event (`image`) | Thumbnail of the most recent recording |
| Doorcam (`camera`) | Live video (RTSP). The doorcam is only woken when viewing starts |

It also provides:

- **Recording browser**: browse and play the recordings still kept on the server, by device and date, under "ADT Caps Home" in the media browser.
- **Automatic recording archive**: download recordings to a media folder before the server deletes them (optional, off by default).

## Installation

1. In HACS, open **Integrations → menu → Custom repositories** and add this repository as an "Integration".
2. Install "ADT Caps Home" and restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration** and choose "ADT Caps Home".

## Login

- **ID and password**: used once to log in and never stored. Only the auto-login token that is issued is stored.
- **Existing auto-login token**: the value used as `ADT_TOKEN` by `adtcapshome-mqtt` can be entered directly.

Unified ID (SSO) and phone login are not supported. When the token is no longer accepted, Home Assistant asks you to log in again.

## Options

| Option | Default | Description |
|---|---|---|
| Fallback polling interval | 60 s | Covers missed events. State changes are normally applied immediately by push |
| Archive doorcam recordings | Off | Downloads each recording once it is saved |
| Media folder | `local` | A media folder registered in Home Assistant |
| Folder inside the media folder | (none) | Path inside the media folder, as shown in the media browser |
| File path template | See below | Storage path and file name |
| Delete archived recordings after | 0 days | 0 never deletes |

### Automatic archive

The default template is:

```
{device_type}/{device_id}/{time:%Y/%m/%d}/{device_id}_{time:%Y-%m-%d_%H-%M-%S}.mp4
```

Example: `DOORCAM/R10000123456/2026/11/28/R10000123456_2026-11-28_05-18-37.mp4`

- Available fields are `{device_type}`, `{device_id}`, `{device_name}`, `{status_type}`, `{noti_id}` and `{time:<strftime format>}`. `time` is the recording time.
- A recording is not downloaded again when a file already exists at its path.
- Recordings made while Home Assistant was down are filled in on the next start, as far back as the server still keeps them.
- **The "media folder + folder inside it" must already exist; the integration never creates it.** This keeps recordings from piling up on the internal disk when a network share is not mounted. If the folder is missing, archiving is skipped and a warning is logged.
- With a retention above 0, files under that folder that match the template and are older than the limit are deleted once a day. **Files stored earlier are included.**

On Home Assistant OS, if you added network storage with the "Media" usage, the media folder is `local` and the folder inside it is the name of that storage.

## Automating on doorcam events

The `event` entity has these event types:

| Type | Meaning |
|---|---|
| `motion` | Motion detected |
| `record` | Recording |
| `prowl` | Loitering detected |
| `recording_saved` | The recording was saved on the server |

`recording_saved` carries `video_url` and `thumbnail_url`, and with the archive enabled also the `file_path` once archiving has finished.

```yaml
triggers:
  - trigger: state
    entity_id: event.front_door_event
conditions:
  - "{{ trigger.to_state.attributes.event_type == 'recording_saved' }}"
actions:
  - action: notify.mobile_app_phone
    data:
      message: The doorcam recording was saved.
      data:
        image: "{{ trigger.to_state.attributes.thumbnail_url }}"
```

## Notes

- Disarming does not ask for a code. Restrict access on the Home Assistant side if you need to.
- Each live view wakes the doorcam, which uses battery on battery models. The stream is released about 10 seconds after the last viewer leaves.
- Accounts with more than one security location have not been tested.

## License

AGPL-3.0-or-later
