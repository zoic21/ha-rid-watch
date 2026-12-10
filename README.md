# Rid Watch

Rid Watch is a Home Assistant integration in development for receiving and decoding drone Remote ID broadcasts locally.

The planned setup uses an ESP32 running ESPHome as the radio receiver. The ESP32 forwards received frames over the local network to Home Assistant, where the Rid Watch integration will decode them and expose detections. No separate analysis container is needed in this design.

## Project status

The HACS repository structure is in place. The ESPHome receiver, Remote ID decoder, and Home Assistant setup flow are still in development.

Once the first functional version is available, Rid Watch can be added in HACS as a custom repository of type **Integration** using `https://github.com/zoic21/ha-rid-watch`.
