#include "../esphome/rid_watch_parser.h"
#include "../esphome/rid_watch_receiver.h"

#include <algorithm>
#include <cassert>
#include <random>
#include <string>
#include <utility>
#include <vector>

using Bytes = std::vector<uint8_t>;
using Reports = std::vector<std::pair<std::string, Bytes>>;

Reports reports(const Bytes &frame) {
  Reports result;
  rid_watch::for_each_payload(frame.data(), frame.size(), [&](const char *transport, const uint8_t *data, size_t size) {
    result.emplace_back(transport, Bytes(data, data + size));
  });
  return result;
}

void check_beacons() {
  Bytes beacon(36);
  beacon[0] = 0x80;
  beacon.insert(beacon.end(), {0xdd, 5, 0x6a, 0x5c, 0x35, 1, 21,
                               0xdd, 5, 0x90, 0x3a, 0xe6, 0x0d, 22,
                               0xdd, 5, 0xfa, 0x0b, 0xbc, 0x0d, 23});
  Reports expected{{"fr_beacon", {21}}, {"wifi_beacon", {22}}, {"wifi_beacon", {23}}};
  assert(reports(beacon) == expected);
  beacon.pop_back();
  expected.pop_back();
  assert(reports(beacon) == expected);
}

void check_nan() {
  Bytes frame(24);
  frame[0] = 0xd0;
  frame.insert(frame.end(), {4, 9, 0x50, 0x6f, 0x9a, 0x13});
  const Bytes descriptor{3, 11, 0, 0x88, 0x69, 0x19, 0x9d, 0x92, 0x09, 1, 0, 0x10, 1, 24};
  frame.insert(frame.end(), descriptor.begin(), descriptor.end());
  const Reports expected{{"wifi_nan", {24}}};
  assert(reports(frame) == expected);
  frame.pop_back();
  assert(reports(frame).empty());
}

void check_scan_health() {
  rid_watch::ChannelScan scan{};
  assert(!scan.healthy());
  scan = {6, 3};
  const auto fail = [](uint8_t) { return false; };
  const auto success = [](uint8_t) { return true; };
  scan.hop(1, fail);
  assert(scan.healthy() && scan.active == 6);
  scan.hop(11, success);
  assert(scan.healthy() && scan.active == 11);
  scan.hop(6, fail);
  scan.hop(1, fail);
  assert(scan.healthy());
  scan.hop(11, success);  // Already on 11, no real change of channel.
  assert(!scan.healthy());
  scan.hop(6, fail);
  assert(!scan.healthy());
  scan.hop(1, success);
  assert(scan.healthy() && scan.active == 1);
  scan = {6, 1};
  scan.hop(6, fail);
  assert(scan.healthy());
}

void check_scan(unsigned dwell, const std::vector<int> &channels) {
  // Exercise the configured channel list and the receiver's 25 ms polling cadence.
  for (unsigned seed = 0; seed < 32; ++seed) {
    std::mt19937 random(seed);
    std::vector<int> timeline;
    for (size_t i = 0; timeline.size() < 2400; ++i) {
      size_t index = i % channels.size();
      auto duration = index == 0 ? rid_watch::first_dwell_ms(dwell, random()) : dwell;
      timeline.insert(timeline.end(), (duration + 24) / 25, channels[index]);
    }
    for (unsigned period : {20U, 40U, 80U, 120U}) {
      for (unsigned phase = 0; phase < period; ++phase) {
        bool heard = false;
        for (size_t tick = phase; tick < 2400; tick += period)
          heard |= timeline[tick] == 6;
        assert(heard);
      }
    }
  }
}

int main(int argc, char **argv) {
  assert(argc > 2);
  std::vector<int> channels;
  for (int i = 2; i < argc; ++i)
    channels.push_back(std::stoi(argv[i]));
  check_beacons();
  check_nan();
  check_scan_health();
  check_scan(std::stoul(argv[1]), channels);
}
