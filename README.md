# Rid Watch

Rid Watch is a Home Assistant integration that decodes drone Remote ID broadcasts received by an ESPHome device on the local network.

The ESP32 receiver forwards Wi-Fi Beacon, Wi-Fi NAN, and French electronic identification payloads to Home Assistant over Ethernet.

## Home Assistant integration

1. In HACS, add `https://github.com/zoic21/ha-rid-watch` as a custom repository of type **Integration**. Download Rid Watch and restart Home Assistant.
2. Set up at least one receiver as described below and add it to the ESPHome integration.
3. Go to **Settings → Devices & services → Add integration → Rid Watch**. Select the ESPHome receivers and enter the detection timeout (30 seconds by default).

Rid Watch adds a drone count and a binary sensor that turns on while at least one drone is detected. Both sensors become unavailable when all selected ESPHome receivers are disconnected. For a live map, add a Home Assistant Map card with `rid_watch` as a geolocation source.

```yaml
type: map
geo_location_sources:
  - rid_watch
```

Map markers show each drone's last available position, altitude, height, speed, course, and receiver signal when provided. A marker disappears when its position expires. A drone can still count as detected while its identification messages are being received. Reports from several receivers are grouped by aircraft identifier when available and by transmitter address otherwise.

Timestamped OpenDroneID positions expire from the time of measurement. Duplicate or delayed measurements do not move the marker back or renew it. For messages without a usable timestamp, Rid Watch uses reception time. The French format has no message counter or timestamp to distinguish repeated transmissions.

The marker's `altitude_reference` specifies the reference for `altitude_m`. OpenDroneID uses the WGS84 ellipsoid (`wgs84_ellipsoid`), while French beacons use mean sea level (`mean_sea_level`). The `height_reference` attribute gives the reference for `height_m` when supplied.

Rid Watch keeps active detections in memory. Home Assistant's Recorder also stores incoming raw frame events by default. To keep the history of the count and presence entities and skip the raw frames, merge this exclusion into your existing `configuration.yaml` and restart Home Assistant.

```yaml
recorder:
  exclude:
    event_types:
      - esphome.rid_watch_frame
```

## ESPHome receiver

The firmware targets the Waveshare ESP32-S3-ETH PoE with W5500 Ethernet. It passively scans Wi-Fi channels 1–13, prioritizes channel 6 and varies the first dwell of each scan to improve reception of periodic signals, and recognizes Remote ID Wi-Fi Beacon, Wi-Fi NAN, and French electronic identification beacons. Both ASD-STAN and legacy Parrot Remote ID beacons are supported. Each matching vendor block is forwarded separately.

1. Copy [`rid-watch.yaml`](esphome/rid-watch.yaml), [`rid_watch_receiver.h`](esphome/rid_watch_receiver.h) and [`rid_watch_parser.h`](esphome/rid_watch_parser.h) to the same ESPHome configuration directory. If you maintain your own YAML, list both headers under `esphome.includes` so ESPHome copies them into the build.
2. Set `rid_watch_api_key` in ESPHome's `secrets.yaml` to a base64-encoded 32-byte key generated with `openssl rand -base64 32`. The API and OTA updates use the same key.
3. Validate and flash the firmware with ESPHome 2026.11.2 or newer. Connect the receiver over Ethernet and add it to the ESPHome integration in Home Assistant.
4. Listen for `esphome.rid_watch_frame` in **Developer tools → Events** to verify reception.

The event carries `version` (`1`), `receiver`, `transport`, `source_mac`, `channel`, `rssi` in dBm, and `payload_hex`. All values are strings. For `wifi_beacon` and `wifi_nan`, the payload starts with the Remote ID message counter followed by the message pack. For `fr_beacon`, it starts with the French TLV data after the vendor header.

Change `rid_wifi_country` and `rid_wifi_channels` together if you use the receiver outside France. Set `rid_wifi_channels: "6"` to monitor that channel continuously.

## Protocol references

- [OpenDroneID reference implementation](https://github.com/opendroneid/opendroneid-core-c)
- [French electronic identification TLVs](https://www.legifrance.gouv.fr/jorf/id/JORFTEXT000039685188)

## Development

Run the Home Assistant tests and native receiver tests with Python 3.14 and a C++17 compiler (`c++`).

```sh
python -m pip install pytest-homeassistant==2026.12.1
python -m pytest -p no:respx -o asyncio_mode=auto -o asyncio_default_fixture_loop_scope=function
```
