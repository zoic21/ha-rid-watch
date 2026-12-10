#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>

namespace rid_watch {

template<typename Emit> void parse_beacon(const uint8_t *data, size_t size, Emit emit) {
  constexpr size_t BEACON_FIXED_SIZE = 12;
  constexpr uint8_t ODID_VENDOR[] = {0xfa, 0x0b, 0xbc, 0x0d};
  constexpr uint8_t PARROT_VENDOR[] = {0x90, 0x3a, 0xe6, 0x0d};
  constexpr uint8_t FR_VENDOR[] = {0x6a, 0x5c, 0x35, 0x01};
  constexpr uint8_t VENDOR_ELEMENT = 0xdd;

  for (size_t offset = BEACON_FIXED_SIZE; offset + 2 <= size;) {
    const uint8_t id = data[offset];
    const size_t length = data[offset + 1];
    offset += 2;
    if (length > size - offset)
      break;

    const uint8_t *value = data + offset;
    if (id == VENDOR_ELEMENT && length > sizeof(ODID_VENDOR)) {
      if (std::memcmp(value, ODID_VENDOR, sizeof(ODID_VENDOR)) == 0 ||
          std::memcmp(value, PARROT_VENDOR, sizeof(PARROT_VENDOR)) == 0)
        emit("wifi_beacon", value + sizeof(ODID_VENDOR), length - sizeof(ODID_VENDOR));
      else if (std::memcmp(value, FR_VENDOR, sizeof(FR_VENDOR)) == 0)
        emit("fr_beacon", value + sizeof(FR_VENDOR), length - sizeof(FR_VENDOR));
    }
    offset += length;
  }
}

template<typename Emit> void parse_nan(const uint8_t *data, size_t size, Emit emit) {
  constexpr uint8_t NAN_ACTION[] = {0x04, 0x09, 0x50, 0x6f, 0x9a, 0x13};
  constexpr uint8_t ODID_SERVICE_ID[] = {0x88, 0x69, 0x19, 0x9d, 0x92, 0x09};
  constexpr uint8_t SERVICE_DESCRIPTOR = 0x03;
  constexpr uint8_t SERVICE_INFO_PRESENT = 0x10;
  constexpr size_t SERVICE_CONTROL_OFFSET = 8;
  constexpr size_t SERVICE_INFO_LENGTH_OFFSET = 9;
  constexpr size_t SERVICE_INFO_OFFSET = 10;

  if (size < sizeof(NAN_ACTION) || std::memcmp(data, NAN_ACTION, sizeof(NAN_ACTION)) != 0)
    return;

  for (size_t offset = sizeof(NAN_ACTION); offset + 3 <= size;) {
    const uint8_t id = data[offset];
    const size_t length = data[offset + 1] | (static_cast<size_t>(data[offset + 2]) << 8);
    offset += 3;
    if (length > size - offset)
      break;

    const uint8_t *value = data + offset;
    if (id == SERVICE_DESCRIPTOR && length > SERVICE_INFO_OFFSET &&
        std::memcmp(value, ODID_SERVICE_ID, sizeof(ODID_SERVICE_ID)) == 0 &&
        value[SERVICE_CONTROL_OFFSET] == SERVICE_INFO_PRESENT) {
      const size_t info_length = value[SERVICE_INFO_LENGTH_OFFSET];
      if (info_length != 0 && info_length == length - SERVICE_INFO_OFFSET)
        emit("wifi_nan", value + SERVICE_INFO_OFFSET, info_length);
    }
    offset += length;
  }
}

template<typename Emit> void for_each_payload(const uint8_t *frame, size_t size, Emit emit) {
  constexpr size_t HEADER_SIZE = 24;
  constexpr uint8_t BEACON = 0x80;
  constexpr uint8_t ACTION = 0xd0;
  constexpr uint8_t MORE_FRAGMENTS_OR_PROTECTED = 0x44;
  constexpr uint8_t ORDER = 0x80;
  constexpr size_t HT_CONTROL_SIZE = 4;

  if (size < HEADER_SIZE || (frame[1] & MORE_FRAGMENTS_OR_PROTECTED) != 0 || (frame[22] & 0x0f) != 0)
    return;

  // An Action frame can carry an HT Control field after the management header.
  const size_t header_size = HEADER_SIZE + (frame[0] == ACTION && (frame[1] & ORDER) ? HT_CONTROL_SIZE : 0);
  if (size < header_size)
    return;
  switch (frame[0]) {
    case BEACON:
      parse_beacon(frame + header_size, size - header_size, emit);
      break;
    case ACTION:
      parse_nan(frame + header_size, size - header_size, emit);
      break;
    default:
      return;
  }
}

}  // namespace rid_watch
