#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>

#ifdef ESP_PLATFORM
#include "esphome/components/api/custom_api_device.h"
#include "esphome/core/application.h"
#include "esphome/core/hal.h"
#include "esphome/core/helpers.h"
#include "esphome/core/log.h"

#include <atomic>
#include <string>
#include <esp_err.h>
#include <esp_random.h>
#include <esp_wifi.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#endif

namespace rid_watch {

constexpr const char *TAG = "rid_watch";
constexpr size_t MAX_PAYLOAD_SIZE = 255;
constexpr size_t QUEUE_SIZE = 16;
constexpr size_t MAC_SIZE = 6;

// A longer, variable first dwell shifts the scan relative to periodic broadcasts.
inline uint32_t first_dwell_ms(uint32_t base, uint32_t random) {
  const uint32_t extra = base / 2 + random % (base / 2 + 1);
  return extra > std::numeric_limits<uint32_t>::max() - base ? std::numeric_limits<uint32_t>::max() : base + extra;
}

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

#ifdef ESP_PLATFORM
struct ReceivedFrame {
  const char *transport;
  uint16_t size;
  int8_t rssi;
  uint8_t channel;
  uint8_t source[MAC_SIZE];
  uint8_t payload[MAX_PAYLOAD_SIZE];
};

class WifiReceiver : private esphome::api::CustomAPIDevice {
 public:
  template<size_t N> void start(const uint8_t (&channels)[N], uint32_t dwell_ms, const char *country) {
    channels_ = channels;
    channel_count_ = N;
    dwell_ms_ = dwell_ms;
    if (dwell_ms_ < 25 || N == 0 || std::strlen(country) != 2) {
      ESP_LOGE(TAG, "Configure Wi-Fi channels, a dwell of at least 25 ms and a two-letter country code");
      return;
    }
    for (uint8_t channel : channels) {
      if (channel < 1 || channel > 13) {
        ESP_LOGE(TAG, "Invalid 2.4 GHz channel: %u", static_cast<unsigned>(channel));
        return;
      }
    }

    queue_ = xQueueCreateStatic(QUEUE_SIZE, sizeof(ReceivedFrame), queue_storage_, &queue_state_);
    wifi_init_config_t config = WIFI_INIT_CONFIG_DEFAULT();
    config.nvs_enable = 0;
    if (!check(esp_wifi_init(&config), "initialize"))
      return;

    active_receiver_ = this;
    const wifi_promiscuous_filter_t filter{.filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT};
    if (!check(esp_wifi_set_mode(WIFI_MODE_NULL), "set receive-only mode") ||
        !check(esp_wifi_start(), "start") ||
        !check(esp_wifi_set_country_code(country, false), "set country") ||
        !check(esp_wifi_set_promiscuous_filter(&filter), "filter management frames") ||
        !check(esp_wifi_set_promiscuous_rx_cb(receive), "register receive callback") ||
        !check(esp_wifi_set_promiscuous(true), "enable packet reception") ||
        !set_channel(channels_[0])) {
      esp_wifi_stop();
      esp_wifi_deinit();
      return;
    }

    current_dwell_ms_ = first_dwell_ms(dwell_ms_, esp_random());
    started_ = true;
    last_hop_ms_ = esphome::millis();
    ESP_LOGI(TAG, "Listening for Remote ID on %u channel entries", static_cast<unsigned>(channel_count_));
  }

  void poll(bool connected) {
    if (!started_)
      return;

    const uint32_t now = esphome::millis();
    if (channel_count_ > 1 && now - last_hop_ms_ >= current_dwell_ms_) {
      const uint8_t previous = channels_[channel_index_];
      channel_index_ = (channel_index_ + 1) % channel_count_;
      if (channels_[channel_index_] != previous)
        set_channel(channels_[channel_index_]);
      current_dwell_ms_ = channel_index_ == 0 ? first_dwell_ms(dwell_ms_, esp_random()) : dwell_ms_;
      last_hop_ms_ = now;
    }

    ReceivedFrame frame;
    for (size_t i = 0; i < 4 && xQueueReceive(queue_, &frame, 0) == pdTRUE; ++i) {
      if (connected)
        publish(frame);
    }

    if (now - last_report_ms_ >= 60000) {
      last_report_ms_ = now;
      const unsigned dropped = dropped_.exchange(0, std::memory_order_relaxed);
      if (dropped != 0)
        ESP_LOGW(TAG, "Dropped %u Remote ID frames while the receive queue was full", dropped);
    }
  }

 private:
  static bool check(esp_err_t result, const char *operation) {
    if (result == ESP_OK)
      return true;
    ESP_LOGE(TAG, "Wi-Fi could not %s: %s", operation, esp_err_to_name(result));
    return false;
  }

  static bool set_channel(uint8_t channel) {
    return check(esp_wifi_set_channel(channel, WIFI_SECOND_CHAN_NONE), "set channel");
  }

  static void receive(void *buffer, wifi_promiscuous_pkt_type_t type) {
    constexpr size_t FCS_SIZE = 4;
    if (type != WIFI_PKT_MGMT)
      return;
    const auto *packet = static_cast<const wifi_promiscuous_pkt_t *>(buffer);
    if (packet->rx_ctrl.rx_state != 0 || packet->rx_ctrl.sig_len < FCS_SIZE)
      return;

    for_each_payload(packet->payload, packet->rx_ctrl.sig_len - FCS_SIZE,
                     [packet](const char *transport, const uint8_t *data, size_t size) {
      if (size > MAX_PAYLOAD_SIZE)
        return;
      ReceivedFrame frame{};
      frame.transport = transport;
      frame.size = size;
      frame.rssi = packet->rx_ctrl.rssi;
      frame.channel = packet->rx_ctrl.channel;
      std::memcpy(frame.source, packet->payload + 10, sizeof(frame.source));  // Address 2
      std::memcpy(frame.payload, data, size);
      auto &receiver = *active_receiver_;
      if (xQueueSend(receiver.queue_, &frame, 0) != pdTRUE)
        receiver.dropped_.fetch_add(1, std::memory_order_relaxed);
    });
  }

  void publish(const ReceivedFrame &frame) {
    char source[esphome::format_hex_pretty_size(MAC_SIZE)];
    char payload[esphome::format_hex_size(MAX_PAYLOAD_SIZE)];
    esphome::format_hex_pretty_to(source, frame.source, MAC_SIZE);
    esphome::format_hex_to(payload, frame.payload, frame.size);

    fire_homeassistant_event("esphome.rid_watch_frame", {
        {"version", "1"},
        {"receiver", esphome::App.get_name().c_str()},
        {"transport", frame.transport},
        {"source_mac", source},
        {"channel", std::to_string(frame.channel)},
        {"rssi", std::to_string(frame.rssi)},
        {"payload_hex", payload},
    });
  }

  static inline WifiReceiver *active_receiver_{};
  QueueHandle_t queue_{};
  StaticQueue_t queue_state_{};
  uint8_t queue_storage_[QUEUE_SIZE * sizeof(ReceivedFrame)]{};
  std::atomic<unsigned> dropped_{};
  const uint8_t *channels_{};
  size_t channel_count_{};
  size_t channel_index_{};
  uint32_t dwell_ms_{};
  uint32_t current_dwell_ms_{};
  uint32_t last_hop_ms_{};
  uint32_t last_report_ms_{};
  bool started_{};
};

inline WifiReceiver receiver;
#endif

}  // namespace rid_watch
