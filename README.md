# Rid Watch

Rid Watch is a Home Assistant integration that decodes drone Remote ID broadcasts received by an ESPHome device on the local network.

The ESP32 receiver forwards Wi-Fi Beacon, Wi-Fi NAN, and French electronic identification payloads to Home Assistant over Ethernet.

## Home Assistant integration

Requires Home Assistant 2026.1.0 or newer.

1. In HACS, add `https://github.com/zoic21/ha-rid-watch` as a custom repository of type **Integration**. Download Rid Watch and restart Home Assistant.
2. Set up at least one receiver as described below and add it to the ESPHome integration.
3. Go to **Settings → Devices & services → Add integration → Rid Watch**. Select the ESPHome receivers and enter the detection timeout (30 seconds by default).

Rid Watch adds a drone count and a binary sensor that turns on while at least one drone is detected. Both sensors become unavailable until at least one selected receiver is connected and responds with its radio ready. For a live map, add a Home Assistant Map card with `rid_watch` as a geolocation source.

```yaml
type: map
geo_location_sources:
  - rid_watch
```

Map markers show each drone's last available position, altitude, height, speed, course, and receiver signal when provided. When only the signal strength changes, the marker refreshes at most once every 30 seconds. If only the receiver, channel or transport changes, Rid Watch waits two seconds before switching the displayed radio information. Movement and other telemetry changes appear on the next one-second update. A marker disappears when its position expires. A drone can still count as detected while its identification messages are being received. Reports from several receivers are grouped by aircraft identifier when available and by transmitter address otherwise.

Timestamped OpenDroneID positions expire from the time of measurement. Duplicate or delayed measurements do not move the marker back or renew it. For messages without a usable timestamp, Rid Watch uses reception time. The French format has no message counter or timestamp to distinguish repeated transmissions.

The marker's `altitude_reference` specifies the reference for `altitude_m`. OpenDroneID uses the WGS84 ellipsoid (`wgs84_ellipsoid`), while French beacons use mean sea level (`mean_sea_level`). The `height_reference` attribute gives the reference for `height_m` when supplied.

Rid Watch reads raw frames over the receiver's existing encrypted ESPHome API connection and decodes them in memory. Recorder can keep the normal history of the count and presence entities without a raw event for each frame. No Recorder configuration is required.

### Map history and privacy

Live markers display the aircraft identifier and coordinates. Starting with 0.2.0-beta.2, Rid Watch excludes the coordinates, aircraft ID and display name from new Recorder state attributes. Marker entity IDs use temporary numbers such as `geo_location.rid_watch_drone_1`. Use the `rid_watch` geolocation source for zone automations and maps. If you referenced a previous marker ID directly, update that reference.

Recorder can still store distance, telemetry and radio information. To omit all marker history while keeping count and presence, optionally add `geo_location.rid_watch_drone_*` to the existing `recorder.exclude.entity_globs` list. This does not erase older records or affect data recorded separately by automations or other integrations.

### Upgrading

**From 0.2.0-beta.1:** Update the integration in HACS and restart Home Assistant. For radio scan health reporting, replace [`rid_watch_receiver.h`](esphome/rid_watch_receiver.h), then rebuild and flash each receiver. The previous firmware is compatible but cannot report scan failures.

**From 0.1.0:** Update the HACS integration and flash each selected receiver with the three ESPHome files from the same release. Keep your existing API key and receiver selection. A receiver running the old firmware will appear unavailable to Rid Watch and will continue sending raw events until it is updated. After updating all receivers, you can remove the previous `esphome.rid_watch_frame` exclusion if you added it.

## ESPHome receiver

The firmware targets the Waveshare ESP32-S3-ETH PoE with W5500 Ethernet. It passively scans Wi-Fi channels 1–13, prioritizes channel 6 and varies the first dwell of each scan to improve reception of periodic signals, and recognizes Remote ID Wi-Fi Beacon, Wi-Fi NAN, and French electronic identification beacons. Both ASD-STAN and legacy Parrot Remote ID beacons are supported. Each matching vendor block is forwarded separately.

1. Copy [`rid-watch.yaml`](esphome/rid-watch.yaml), [`rid_watch_receiver.h`](esphome/rid_watch_receiver.h) and [`rid_watch_parser.h`](esphome/rid_watch_parser.h) to the same ESPHome configuration directory. If you maintain your own YAML, list both headers under `esphome.includes` so ESPHome copies them into the build.
2. Set `rid_watch_api_key` in ESPHome's `secrets.yaml` to a base64-encoded 32-byte key generated with `openssl rand -base64 32`. The API and OTA updates use the same key.
3. Validate and flash the firmware with ESPHome 2026.11.2 or newer. Connect the receiver over Ethernet and add it to the ESPHome integration in Home Assistant.
4. After selecting the receiver in Rid Watch, check the drone count. With a single healthy receiver and no detections it reads **0**. **Unavailable** means Rid Watch has not received a healthy reply from any selected receiver.

Rid Watch keeps one native `rid_watch_read_frames` request open per selected receiver. The ESP32 replies as soon as frames are available, or after five seconds with an empty batch while idle. Each reply carries up to four frames from a 16-frame queue. The integration uses each frame's age at transmission to expire detections. Frames can be lost when the queue fills or the connection drops. The integration resumes reading automatically when ESPHome reconnects.

After a full scan without a successful channel change, the receiver reports its radio unavailable and continues retrying. It automatically recovers on the next successful channel change. Fixed-channel operation requires no switching. For multichannel scanning, keep the default 30-second detection timeout to reduce intermittent disappearances between broadcasts.

Change `rid_wifi_country` and `rid_wifi_channels` together if you use the receiver outside France. Set `rid_wifi_channels: "6"` to monitor that channel continuously.

## Protocol references

- [OpenDroneID reference implementation](https://github.com/opendroneid/opendroneid-core-c)
- [French electronic identification TLVs](https://www.legifrance.gouv.fr/jorf/id/JORFTEXT000039685188)

## Development

Run the Home Assistant tests and native receiver tests with Python 3.14 and a C++17 compiler (`c++`).

```sh
python -m pip install pytest-homeassistant==2026.12.1 aioesphomeapi==46.30.0
python -m pytest -p no:respx -o asyncio_mode=auto -o asyncio_default_fixture_loop_scope=function
```
