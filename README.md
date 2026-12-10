# Rid Watch

Rid Watch is a Home Assistant integration in development for receiving and decoding drone Remote ID broadcasts locally.

The ESP32 receiver captures Remote ID broadcasts and forwards their payloads to Home Assistant over Ethernet. The Rid Watch integration will decode those payloads and expose detections.

## ESPHome receiver

The firmware targets the Waveshare ESP32-S3-ETH PoE with W5500 Ethernet. It passively scans Wi-Fi channels 1–13, with extra time on channel 6, and recognizes Remote ID Wi-Fi Beacon, Wi-Fi NAN, and French electronic identification beacons. The receiver uses 2.4 GHz Wi-Fi.

1. Copy [`rid-watch.yaml`](esphome/rid-watch.yaml) and [`rid_watch_receiver.h`](esphome/rid_watch_receiver.h) to the same ESPHome configuration directory.
2. Set `rid_watch_api_key` in ESPHome's `secrets.yaml` to a base64-encoded 32-byte key generated with `openssl rand -base64 32`. The API and OTA updates use the same key.
3. Validate and flash the firmware with ESPHome 2026.11.2 or newer. Connect the receiver over Ethernet and add it to the ESPHome integration in Home Assistant.
4. In the device's ESPHome integration options, enable **Allow the device to perform Home Assistant actions**. Listen for `esphome.rid_watch_frame` in **Developer tools → Events** to verify reception.

The event carries `version` (`1`), `receiver`, `transport`, `source_mac`, `channel`, `rssi` in dBm, and `payload_hex`. All values are strings. For `wifi_beacon` and `wifi_nan`, the payload starts with the Remote ID message counter followed by the message pack. For `fr_beacon`, it starts with the French TLV data after the vendor header.

Change `rid_wifi_country` and `rid_wifi_channels` together if you use the receiver outside France. Set `rid_wifi_channels: "6"` to monitor that channel continuously.

## Project status

The ESPHome receiver can forward raw payloads to the Home Assistant event bus. The Remote ID decoder and Rid Watch setup flow are still in development.

Once the first functional version is available, Rid Watch can be added in HACS as a custom repository of type **Integration** using `https://github.com/zoic21/ha-rid-watch`.
