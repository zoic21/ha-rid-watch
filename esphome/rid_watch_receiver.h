#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>

#ifdef ESP_PLATFORM
#include "rid_watch_parser.h"

#include "esphome/components/json/json_util.h"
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

// Keep scanning after an error. Revisiting the channel we are stuck on
// does not prove that the radio can switch channels again.
struct ChannelScan {
  uint8_t active{};
  size_t cycle_size{};
  size_t missed_slots{};

  bool healthy() const { return missed_slots < cycle_size; }

  template<typename Tune> void hop(uint8_t target, Tune tune) {
    if (target != active && tune(target)) {
      active = target;
      missed_slots = 0;
    } else if ((target != active || missed_slots != 0) && healthy()) {
      ++missed_slots;
    }
  }
};

#ifdef ESP_PLATFORM
struct ReceivedFrame {
  const char *transport;
  uint32_t received_ms;
  uint16_t size;
  int8_t rssi;
  uint8_t channel;
  uint8_t source[MAC_SIZE];
  uint8_t payload[MAX_PAYLOAD_SIZE];
};

class WifiReceiver {
 public:
  template<size_t N> void start(const uint8_t (&channels)[N], uint32_t dwell_ms, const char *country) {
    channels_ = channels;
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
        !check(esp_wifi_set_channel(channels_[0], WIFI_SECOND_CHAN_NONE), "set channel")) {
      esp_wifi_stop();
      esp_wifi_deinit();
      return;
    }

    scan_ = {channels_[0], N};
    current_dwell_ms_ = first_dwell_ms(dwell_ms_, esp_random());
    last_hop_ms_ = esphome::millis();
    ESP_LOGI(TAG, "Listening for Remote ID on %u channel entries", static_cast<unsigned>(N));
  }

  void begin_read() {
    last_read_ms_ = esphome::millis();
    listening_.store(scan_.healthy(), std::memory_order_relaxed);
  }

  bool can_reply() const { return !scan_.healthy() || uxQueueMessagesWaiting(queue_) != 0; }

  void read_frames(JsonObject root) {
    root["version"] = 1;
    root["ready"] = scan_.healthy();
    auto frames = root["frames"].to<JsonArray>();
    if (!scan_.healthy())
      return;
    ReceivedFrame frame;
    for (size_t i = 0; i < 4 && xQueueReceive(queue_, &frame, 0) == pdTRUE; ++i) {
      char source[esphome::format_hex_pretty_size(MAC_SIZE)];
      char payload[esphome::format_hex_size(MAX_PAYLOAD_SIZE)];
      esphome::format_hex_pretty_to(source, frame.source, MAC_SIZE);
      esphome::format_hex_to(payload, frame.payload, frame.size);
      auto row = frames.add<JsonObject>();
      row["source_mac"] = std::string(source);
      row["payload_hex"] = std::string(payload);
      row["transport"] = frame.transport;
      row["channel"] = frame.channel;
      row["rssi"] = frame.rssi;
      row["age_ms"] = esphome::millis() - frame.received_ms;
    }
  }

  void poll() {
    if (scan_.cycle_size == 0)
      return;

    const uint32_t now = esphome::millis();
    if (scan_.cycle_size > 1 && now - last_hop_ms_ >= current_dwell_ms_) {
      channel_index_ = (channel_index_ + 1) % scan_.cycle_size;
      const bool was_healthy = scan_.healthy();
      scan_.hop(channels_[channel_index_], [](uint8_t channel) {
        return esp_wifi_set_channel(channel, WIFI_SECOND_CHAN_NONE) == ESP_OK;
      });
      if (was_healthy && !scan_.healthy()) {
        listening_.store(false, std::memory_order_relaxed);
        xQueueReset(queue_);
        ESP_LOGE(TAG, "Wi-Fi channel switching failed for an entire scan; retrying");
      } else if (!was_healthy && scan_.healthy()) {
        ESP_LOGI(TAG, "Wi-Fi channel switching recovered");
      }
      current_dwell_ms_ = channel_index_ == 0 ? first_dwell_ms(dwell_ms_, esp_random()) : dwell_ms_;
      last_hop_ms_ = now;
    }

    // Stop collecting when the consumer has stopped renewing its 5 s read.
    if (now - last_read_ms_ > 10000 && listening_.exchange(false, std::memory_order_relaxed))
      xQueueReset(queue_);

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

  static void receive(void *buffer, wifi_promiscuous_pkt_type_t type) {
    constexpr size_t FCS_SIZE = 4;
    if (type != WIFI_PKT_MGMT || !active_receiver_->listening_.load(std::memory_order_relaxed))
      return;
    const auto *packet = static_cast<const wifi_promiscuous_pkt_t *>(buffer);
    if (packet->rx_ctrl.rx_state != 0 || packet->rx_ctrl.sig_len < FCS_SIZE)
      return;

    for_each_payload(packet->payload, packet->rx_ctrl.sig_len - FCS_SIZE,
                     [packet](const char *transport, const uint8_t *data, size_t size) {
      if (size > MAX_PAYLOAD_SIZE)
        return;
      ReceivedFrame frame{};
      frame.received_ms = esphome::millis();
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

  static inline WifiReceiver *active_receiver_{};
  QueueHandle_t queue_{};
  StaticQueue_t queue_state_{};
  uint8_t queue_storage_[QUEUE_SIZE * sizeof(ReceivedFrame)]{};
  std::atomic<unsigned> dropped_{};
  std::atomic<bool> listening_{};
  uint32_t last_read_ms_{};
  const uint8_t *channels_{};
  ChannelScan scan_{};
  size_t channel_index_{};
  uint32_t dwell_ms_{};
  uint32_t current_dwell_ms_{};
  uint32_t last_hop_ms_{};
  uint32_t last_report_ms_{};
};

inline WifiReceiver receiver;
#endif

}  // namespace rid_watch
