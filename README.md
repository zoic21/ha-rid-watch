# Rid Watch

Rid Watch is a Home Assistant integration that decodes drone Remote ID broadcasts received by an ESPHome device on the local network.

The ESP32 receiver forwards Wi-Fi Beacon, Wi-Fi NAN, and French electronic identification payloads to Home Assistant over Ethernet.

## Home Assistant integration

1. In HACS, add `https://github.com/zoic21/ha-rid-watch` as a custom repository of type **Integration**. Download Rid Watch and restart Home Assistant.
2. Set up at least one receiver as described below and add it to the ESPHome integration.
3. Go to **Settings → Devices & services → Add integration → Rid Watch**. Select the ESPHome receivers and enter the detection timeout (30 seconds by default).

Rid Watch adds a drone count and a binary sensor that turns on while at least one drone is detected. For a live map, add a Home Assistant Map card with `rid_watch` as a geolocation source.

```yaml
type: map
geo_location_sources:
  - rid_watch
```

Map markers show each drone's last available position, altitude, height, speed, course, and receiver signal when provided. A marker disappears when its position expires. A drone can still count as detected while its identification messages are being received. Reports from several receivers are grouped by aircraft identifier when available and by transmitter address otherwise.

Rid Watch keeps active detections in memory. Home Assistant's recorder can retain the published entity states according to its configuration.

## ESPHome receiver

The firmware targets the Waveshare ESP32-S3-ETH PoE with W5500 Ethernet. It passively scans Wi-Fi channels 1–13, with extra time on channel 6, and recognizes Remote ID Wi-Fi Beacon, Wi-Fi NAN, and French electronic identification beacons. The receiver uses 2.4 GHz Wi-Fi.

1. Copy [`rid-watch.yaml`](esphome/rid-watch.yaml) and [`rid_watch_receiver.h`](esphome/rid_watch_receiver.h) to the same ESPHome configuration directory.
2. Set `rid_watch_api_key` in ESPHome's `secrets.yaml` to a base64-encoded 32-byte key generated with `openssl rand -base64 32`. The API and OTA updates use the same key.
3. Validate and flash the firmware with ESPHome 2026.11.2 or newer. Connect the receiver over Ethernet and add it to the ESPHome integration in Home Assistant.
4. In the device's ESPHome integration options, enable **Allow the device to perform Home Assistant actions**. Listen for `esphome.rid_watch_frame` in **Developer tools → Events** to verify reception.

The event carries `version` (`1`), `receiver`, `transport`, `source_mac`, `channel`, `rssi` in dBm, and `payload_hex`. All values are strings. For `wifi_beacon` and `wifi_nan`, the payload starts with the Remote ID message counter followed by the message pack. For `fr_beacon`, it starts with the French TLV data after the vendor header.

Change `rid_wifi_country` and `rid_wifi_channels` together if you use the receiver outside France. Set `rid_wifi_channels: "6"` to monitor that channel continuously.

## Protocol references

- [OpenDroneID reference implementation](https://github.com/opendroneid/opendroneid-core-c)
- [French electronic identification TLVs](https://www.legifrance.gouv.fr/jorf/id/JORFTEXT000039685188)

## Development

Run the integration tests with Python 3.14 and `pytest-homeassistant`.

```sh
python -m pip install pytest-homeassistant==2026.12.1
python -m pytest -p no:respx -o asyncio_mode=auto -o asyncio_default_fixture_loop_scope=function
```
