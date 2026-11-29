// SPDX-License-Identifier: GPL-3.0+

#include "gt4gs_queue.h"

#include <array>
#include <cstdio>
#include <cstring>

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
  std::puts("GIF queue payload, ownership, sequence, shutdown, and timing passed");
}
