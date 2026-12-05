// SPDX-License-Identifier: GPL-3.0+

#include "gt4gs_queue.h"

#include <array>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <future>

namespace {

bool CheckQueueTiming() {
  gt4gs::QueueSource queue("SCUS-97328", true);
  const std::array<std::uint8_t, 16> packet{};
  queue.PushGif(1, packet.data(), packet.size());
  const std::uint64_t request = queue.PushReadFifoNoWait(1);
  queue.PushVsync(false);
  if (request == 0 || queue.TakeTimingWindow(2)) return false;

  gt4gs::Record record;
  if (queue.Next(record, nullptr) != gt4gs::Source::NextResult::Record) return false;
  queue.Release();
  if (queue.Next(record, nullptr) != gt4gs::Source::NextResult::Record ||
      record.type != static_cast<std::uint16_t>(gs_stream::RecordType::read_fifo)) return false;
  queue.CompleteReadback(request, packet.size(), gs_stream::kReadbackOk);
  queue.Release();

  const auto timing = queue.TakeTimingWindow(1);
  if (!timing || timing->first_vsync != 1 || timing->last_vsync != 1 ||
      timing->peak_queued_bytes != sizeof(gs_stream::GifPayload) + packet.size() +
                                      sizeof(gs_stream::ReadFifoPayload) + sizeof(gs_stream::VsyncPayload) ||
      timing->gif_build.count != 1 || timing->gif_enqueue.count != 1 ||
      timing->async_readback_reply.count != 1 || timing->capacity_wait.count != 0 ||
      timing->vsync_wait.count != 0 || timing->readback_wait.count != 0 || timing->consumer_idle.count != 0) {
    return false;
  }

  queue.PushVsync(true);
  const auto next = queue.TakeTimingWindow(1);
  return next && next->first_vsync == 2 && next->last_vsync == 2 && next->gif_build.count == 0 &&
         next->async_readback_reply.count == 0;
}

bool CheckTaggedGif() {
  using gs_stream::GifPayload;
  using gs_stream::RecordType;
  gt4gs::QueueSource queue("SCUS-97328");
  const std::array<std::uint8_t, 16> packet = {0x42, 0x10, 0xAB};
  queue.PushGif(1, packet.data(), packet.size(), 42, 511);
  queue.PushGif(1, packet.data(), packet.size(), 42, 512);
  queue.PushGif(2, packet.data(), packet.size(), 42, 511);

  for (std::uint8_t index = 0; index < 3; ++index) {
    gt4gs::Record record;
    if (queue.Next(record, nullptr) != gt4gs::Source::NextResult::Record ||
        record.type != static_cast<std::uint16_t>(RecordType::gif) ||
        record.payload_bytes != sizeof(GifPayload) + packet.size()) return false;
    GifPayload header{};
    std::memcpy(&header, record.payload, sizeof(header));
    const bool tagged = index == 0;
    const bool correct = header.path == (index == 2 ? 2 : 1) &&
        header.bytes == packet.size() && header.flags == 0 &&
        header.reserved1 == (tagged ? 42u : 0u) &&
        header.reserved0[0] == (tagged ? 255u : 0u) &&
        header.reserved0[1] == (tagged ? 1u : 0u) && header.reserved0[2] == 0 &&
        std::memcmp(record.payload + sizeof(header), packet.data(), packet.size()) == 0;
    queue.Release();
    if (!correct) return false;
  }
  return true;
}

bool CheckGpuOnlyReadback() {
  gt4gs::QueueSource queue("SCUS-97328");
  const auto request = queue.PushReadFifoNoWait(128, 42);
  gt4gs::Record record;
  if (request == 0 || queue.Next(record, nullptr) != gt4gs::Source::NextResult::Record ||
      record.type != static_cast<std::uint16_t>(gs_stream::RecordType::read_fifo) ||
      record.flags != gs_stream::kRecordFlagFlareGpuOnly ||
      record.payload_bytes != sizeof(gs_stream::ReadFifoPayload)) return false;
  gs_stream::ReadFifoPayload read{};
  std::memcpy(&read, record.payload, sizeof(read));
  queue.CompleteReadback(request, 0, gs_stream::kReadbackOk);
  queue.Release();
  return read.qwords == 128 && read.reserved == 42 && read.request_id == request;
}

bool CheckTaggedReadback() {
  gt4gs::QueueSource queue("SCUS-97328");
  std::array<std::uint8_t, 128 * 16> reply{};
  auto producer = std::async(std::launch::async, [&] {
    return queue.PushReadFifo(reply.data(), 128, 42);
  });
  gt4gs::Record record;
  if (queue.Next(record, nullptr) != gt4gs::Source::NextResult::Record ||
      record.type != static_cast<std::uint16_t>(gs_stream::RecordType::read_fifo) ||
      record.payload_bytes != sizeof(gs_stream::ReadFifoPayload)) {
    queue.Abort("test: missing tagged read");
    return false;
  }
  gs_stream::ReadFifoPayload read{};
  std::memcpy(&read, record.payload, sizeof(read));
  std::uint64_t capacity = 0;
  std::uint8_t* data = queue.ResponseArea(&capacity);
  if (read.qwords != 128 || read.reserved != 42 || data == nullptr || capacity < reply.size()) {
    queue.Abort("test: invalid tagged read");
    return false;
  }
  std::memset(data, 0xA5, reply.size());
  queue.CompleteReadback(read.request_id, reply.size(), gs_stream::kReadbackOk);
  queue.Release();
  std::array<std::uint8_t, 128 * 16> expected;
  expected.fill(0xA5);
  return producer.get() && reply == expected;
}

bool CheckQualifiedFlareReadback(std::uint32_t status, std::size_t bytes, Gt4gsFlareReadResult expected_result) {
  gt4gs::QueueSource queue("SCUS-97328");
  std::array<std::uint8_t, 128 * 16> reply;
  reply.fill(0xCC);
  auto producer = std::async(std::launch::async, [&] { return queue.PushFlareRead(reply.data(), 42); });
  gt4gs::Record record;
  if (queue.Next(record, nullptr) != gt4gs::Source::NextResult::Record ||
      record.type != static_cast<std::uint16_t>(gs_stream::RecordType::read_fifo) ||
      record.flags != gt4gs::kRecordFlagFlareQualified ||
      record.payload_bytes != sizeof(gs_stream::ReadFifoPayload)) {
    queue.Abort("test: missing qualified read");
    return false;
  }
  gs_stream::ReadFifoPayload read{};
  std::memcpy(&read, record.payload, sizeof(read));
  std::uint64_t capacity = 0;
  std::uint8_t *data = queue.ResponseArea(&capacity);
  if (read.qwords != 128 || read.reserved != 42 || !data || capacity < bytes ||
      producer.wait_for(std::chrono::milliseconds(0)) == std::future_status::ready) {
    queue.Abort("test: invalid or prematurely completed qualified read");
    return false;
  }
  std::memset(data, 0xA5, bytes);
  queue.CompleteReadback(read.request_id, bytes, status);
  queue.Release();

  std::array<std::uint8_t, 128 * 16> expected;
  expected.fill(expected_result == GT4GS_FLARE_READ_EXACT ? 0xA5 : 0xCC);
  return producer.get() == expected_result && reply == expected;
}

bool CheckFramesInFlight(std::uint32_t requested_limit, std::uint32_t expected_limit) {
  using namespace std::chrono_literals;
  gt4gs::QueueSource queue("SCUS-97328", true, requested_limit);

  auto fill_queue = std::async(std::launch::async, [&] {
    for (std::uint32_t i = 0; i < expected_limit; ++i) queue.PushVsync(false);
  });
  if (fill_queue.wait_for(2s) != std::future_status::ready) {
    queue.Abort("test: producer blocked before reaching the in-flight limit");
    return false;
  }
  fill_queue.get();
  const auto initial = queue.TakeTimingWindow(expected_limit);
  if (!initial || initial->last_vsync != expected_limit || initial->vsync_wait.count != 0) return false;

  auto post_extra_frame = std::async(std::launch::async, [&] { queue.PushVsync(false); });
  gt4gs::Record record;
  for (std::uint32_t i = 0; i <= expected_limit; ++i) {
    if (queue.Next(record, nullptr) != gt4gs::Source::NextResult::Record) {
      queue.Abort("test: failed to receive posted frame");
      return false;
    }
    queue.Release();
  }
  const bool waited = post_extra_frame.wait_for(50ms) == std::future_status::timeout;
  queue.CompleteVsync();
  if (post_extra_frame.wait_for(2s) != std::future_status::ready) {
    queue.Abort("test: frame completion did not release producer");
    return false;
  }
  post_extra_frame.get();
  const auto extra = queue.TakeTimingWindow(1);
  return waited && extra && extra->last_vsync == expected_limit + 1 && extra->vsync_wait.count == 1;
}

}  // namespace

int main() {
  using gt4gs::Record;
  using gt4gs::Source;
  using gs_stream::GifPayload;
  using gs_stream::RecordType;

  gt4gs::QueueSource queue("SCUS-97328");
  const std::array<std::uint8_t, 16> expected{0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15};
  auto caller_buffer = expected;
  queue.PushGif(2, nullptr, 0);
  queue.PushGif(0, caller_buffer.data(), caller_buffer.size());
  caller_buffer.fill(0xFF);
  queue.PushGif(4, caller_buffer.data(), caller_buffer.size());
  queue.PushShutdown();

  const auto check_gif = [&](std::uint64_t sequence, std::uint8_t path, const auto &bytes) {
    Record record;
    if (queue.Next(record, nullptr) != Source::NextResult::Record ||
        record.type != static_cast<std::uint16_t>(RecordType::gif) || record.flags != 0 ||
        record.sequence != sequence || record.payload_bytes != sizeof(GifPayload) + bytes.size()) {
      return false;
    }
    GifPayload header{};
    header.path = path;
    header.bytes = bytes.size();
    const bool matches = std::memcmp(record.payload, &header, sizeof(header)) == 0 &&
                         std::memcmp(record.payload + sizeof(header), bytes.data(), bytes.size()) == 0;
    queue.Release();
    return matches;
  };
  Record shutdown;
  if (!check_gif(1, 1, expected) || !check_gif(2, 3, caller_buffer) ||
      queue.Next(shutdown, nullptr) != Source::NextResult::Record ||
      shutdown.type != static_cast<std::uint16_t>(RecordType::control) || shutdown.sequence != 3) {
    std::fputs("GIF record bytes, ownership, or ordering changed\n", stderr);
    return 1;
  }
  queue.Release();
  if (queue.Next(shutdown, nullptr) != Source::NextResult::End) {
    std::fputs("Queue did not end after draining the shutdown record\n", stderr);
    return 1;
  }
  if (queue.TakeTimingWindow(1) || !CheckQueueTiming()) {
    std::fputs("Queue timing opt-in, counters, or window reset failed\n", stderr);
    return 1;
  }
  if (!CheckTaggedGif()) {
    std::fputs("Tagged PATH1 lost its pixel, generation, or packet bytes\n", stderr);
    return 1;
  }
  if (!CheckGpuOnlyReadback()) {
    std::fputs("GPU-only FIFO lost its mode, generation, or request ID\n", stderr);
    return 1;
  }
  if (!CheckTaggedReadback()) {
    std::fputs("Tagged FIFO lost its generation or reply bytes\n", stderr);
    return 1;
  }
  if (!CheckQualifiedFlareReadback(gs_stream::kReadbackOk, 128 * 16, GT4GS_FLARE_READ_EXACT) ||
      !CheckQualifiedFlareReadback(gt4gs::kReadbackGpuOwned, 0, GT4GS_FLARE_READ_GPU_OWNED) ||
      !CheckQualifiedFlareReadback(gs_stream::kReadbackOk, 16, GT4GS_FLARE_READ_FAILED)) {
    std::fputs("Qualified flare read accepted an incomplete or premature reply\n", stderr);
    return 1;
  }
  if (!CheckFramesInFlight(2, 2) || !CheckFramesInFlight(3, 3) || !CheckFramesInFlight(4, 2)) {
    std::fputs("Graphics transport in-flight limit or completion behavior changed\n", stderr);
    return 1;
  }
  std::puts("GIF queue payload, ownership, sequence, shutdown, timing, and in-flight limits passed");
}
