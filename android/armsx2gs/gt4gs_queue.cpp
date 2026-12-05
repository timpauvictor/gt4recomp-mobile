// SPDX-License-Identifier: GPL-3.0+
//
// GT4Recomp private Android test build (PCSX2-tainted, GPL). The in-process transport (queue_source.h).

#include "gt4gs_queue.h"

#include <algorithm>
#include <chrono>
#include <cstring>
#include <utility>

namespace gt4gs {

using gs_stream::ControlKind;
using gs_stream::ControlPayload;
using gs_stream::GifPayload;
using gs_stream::PrivPayload;
using gs_stream::ReadFifoPayload;
using gs_stream::RecordType;
using gs_stream::ResetKind;
using gs_stream::ResetPayload;
using gs_stream::VsyncPayload;

QueueSource::QueueSource(std::string serial, bool timing_enabled, std::uint32_t frames_in_flight)
    : serial_(std::move(serial)), timing_enabled_(timing_enabled),
      frames_in_flight_(frames_in_flight == 3 ? 3 : kDefaultFramesInFlight), response_(kResponseCapacity) {}

void QueueSource::AddSample(DurationSamples &samples, Clock::duration duration) {
  const auto ns = static_cast<std::uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(duration).count());
  ++samples.count;
  samples.total_ns += ns;
  samples.max_ns = std::max(samples.max_ns, ns);
}

std::optional<QueueSource::TimingWindow> QueueSource::TakeTimingWindow(std::uint64_t min_vsyncs) {
  if (!timing_enabled_) return std::nullopt;
  std::lock_guard lock(mutex_);
  if (timing_.first_vsync == 0 || timing_.last_vsync - timing_.first_vsync + 1 < min_vsyncs) return std::nullopt;
  TimingWindow result = timing_;
  timing_ = {};
  timing_.peak_queued_bytes = queued_bytes_;
  return result;
}

QueueSource::~QueueSource() = default;

bool QueueSource::Push(std::uint16_t type, std::uint16_t flags, const void *payload, std::uint32_t bytes,
                       bool async_readback) {
  Job job;
  job.type = type;
  job.flags = flags;
  job.payload_bytes = bytes;
  if (timing_enabled_ && async_readback) job.async_readback_start = Clock::now();
  if (bytes != 0) {
    const auto *first = static_cast<const std::uint8_t *>(payload);
    job.payload.assign(first, first + bytes);
  }
  return Enqueue(std::move(job));
}

bool QueueSource::Enqueue(Job &&job, std::optional<Clock::duration> gif_build_time) {
  const auto enqueue_start = gif_build_time ? Clock::now() : Clock::time_point{};
  {
    std::unique_lock lock(mutex_);
    const auto can_enqueue = [&] { return queued_bytes_ < kMaxQueuedBytes || end_of_stream_ || exited_; };
    const bool blocked = timing_enabled_ && !can_enqueue();
    const auto wait_start = blocked ? Clock::now() : Clock::time_point{};
    space_free_.wait(lock, can_enqueue);
    Clock::duration capacity_wait{};
    if (blocked) {
      capacity_wait = Clock::now() - wait_start;
      AddSample(timing_.capacity_wait, capacity_wait);
    }
    if (end_of_stream_ || exited_) return false;
    job.sequence = ++sequence_;
    queued_bytes_ += job.payload_bytes;
    queue_.push_back(std::move(job));
    if (timing_enabled_) timing_.peak_queued_bytes = std::max(timing_.peak_queued_bytes, queued_bytes_);
    if (gif_build_time) {
      AddSample(timing_.gif_enqueue, Clock::now() - enqueue_start - capacity_wait);
      AddSample(timing_.gif_build, *gif_build_time);
    }
  }
  data_ready_.notify_one();
  return true;
}

void QueueSource::PushGif(int path, const void *data, std::uint32_t bytes,
                          std::uint32_t flare_generation, std::uint16_t flare_pixel) {
  if (bytes == 0) return;
  const auto build_start = timing_enabled_ ? Clock::now() : Clock::time_point{};
  // Protocol 6.1: GifPayload followed by the GIF bytes. The game already applied SIGNAL/FINISH/LABEL to its own copy,
  // as the Windows producer does, so flags stays 0.
  GifPayload header{};
  header.path = static_cast<std::uint8_t>(std::clamp(path, 1, 3));
  header.bytes = bytes;
  if (path == 1 && flare_generation != 0 && flare_pixel < gs_stream::kFlareTablePixels) {
    header.reserved0[0] = static_cast<std::uint8_t>(flare_pixel);
    header.reserved0[1] = static_cast<std::uint8_t>(flare_pixel >> 8);
    header.reserved1 = flare_generation;
  }
  Job job;
  job.type = static_cast<std::uint16_t>(RecordType::gif);
  job.payload.reserve(sizeof(header) + static_cast<std::size_t>(bytes));
  const auto *header_bytes = reinterpret_cast<const std::uint8_t *>(&header);
  const auto *gif_bytes = static_cast<const std::uint8_t *>(data);
  job.payload.insert(job.payload.end(), header_bytes, header_bytes + sizeof(header));
  job.payload.insert(job.payload.end(), gif_bytes, gif_bytes + bytes);
  job.payload_bytes = static_cast<std::uint32_t>(job.payload.size());
  if (timing_enabled_)
    Enqueue(std::move(job), Clock::now() - build_start);
  else
    Enqueue(std::move(job));
}

void QueueSource::PushPrivileged(std::uint32_t address, std::uint64_t value) {
  PrivPayload priv{};
  priv.address = address;
  priv.value = value;
  Push(static_cast<std::uint16_t>(RecordType::priv), 0, &priv, sizeof(priv));
}

void QueueSource::PushVsync(bool odd_field) {
  std::uint64_t posted = 0;
  {
    std::unique_lock lock(mutex_);
    VsyncPayload vsync{};
    vsync.frame = vsyncs_posted_;
    vsync.field = odd_field ? 1u : 0u;
    vsync.flags = gs_stream::kVsyncFlagFieldValid;
    Job job;
    job.type = static_cast<std::uint16_t>(RecordType::vsync);
    job.payload.resize(sizeof(vsync));
    std::memcpy(job.payload.data(), &vsync, sizeof(vsync));
    job.payload_bytes = static_cast<std::uint32_t>(sizeof(vsync));
    job.sequence = ++sequence_;
    queued_bytes_ += job.payload_bytes;
    queue_.push_back(std::move(job));
    posted = ++vsyncs_posted_;
    if (timing_enabled_) timing_.peak_queued_bytes = std::max(timing_.peak_queued_bytes, queued_bytes_);
  }
  data_ready_.notify_one();

  // Protocol 6.3: after posting VSYNC the producer waits while too many frames are in flight. It is the game's pacing
  // clock: the GS thread bumps vsyncs_done once the frame was handed to presentation.
  std::unique_lock lock(mutex_);
  const auto within_limit = [&] {
    return exited_ || end_of_stream_ || posted - vsyncs_done_ <= frames_in_flight_;
  };
  const bool blocked = timing_enabled_ && !within_limit();
  const auto wait_start = blocked ? Clock::now() : Clock::time_point{};
  vsync_done_.wait(lock, within_limit);
  if (blocked) AddSample(timing_.vsync_wait, Clock::now() - wait_start);
  if (timing_enabled_) {
    if (timing_.first_vsync == 0) timing_.first_vsync = posted;
    timing_.last_vsync = posted;
  }
}

bool QueueSource::PushReadFifo(std::uint8_t *data, std::uint32_t qwords, std::uint32_t flare_generation) {
  return ReadFifo(data, qwords, flare_generation, 0) == GT4GS_FLARE_READ_EXACT;
}

Gt4gsFlareReadResult QueueSource::PushFlareRead(std::uint8_t *data, std::uint32_t generation) {
  if (!data || generation == 0) return GT4GS_FLARE_READ_FAILED;
  return ReadFifo(data, 128, generation, kRecordFlagFlareQualified);
}

Gt4gsFlareReadResult QueueSource::ReadFifo(std::uint8_t *data, std::uint32_t qwords, std::uint32_t generation,
                                       std::uint16_t flags) {
  const bool qualified = (flags & kRecordFlagFlareQualified) != 0;
  const std::uint64_t bytes = static_cast<std::uint64_t>(qwords) * 16u;
  std::uint64_t request = 0;
  {
    std::lock_guard lock(mutex_);
    request = ++pending_readback_;
  }
  ReadFifoPayload read{};
  read.qwords = qwords;
  read.reserved = generation;
  read.request_id = request;
  if (!Push(static_cast<std::uint16_t>(RecordType::read_fifo), flags, &read, sizeof(read)) || bytes == 0) {
    if (!qualified && data != nullptr && bytes != 0) std::memset(data, 0, static_cast<std::size_t>(bytes));
    return GT4GS_FLARE_READ_FAILED;
  }

  std::unique_lock lock(mutex_);
  const auto reply_ready = [&] { return exited_ || completed_readback_ >= request; };
  const bool blocked = timing_enabled_ && !reply_ready();
  const auto wait_start = blocked ? Clock::now() : Clock::time_point{};
  const bool answered = readback_done_.wait_for(lock, std::chrono::milliseconds(kReadbackTimeoutMs), reply_ready);
  if (blocked) AddSample(timing_.readback_wait, Clock::now() - wait_start);
  const bool ok = answered && completed_readback_ >= request && readback_status_ != gs_stream::kReadbackFailed;
  if (!ok) {
    std::fprintf(stderr, "[gt4gs] READ_FIFO %llu qwords failed (timeout %u ms)%s\n",
                 static_cast<unsigned long long>(qwords), kReadbackTimeoutMs,
                 qualified ? "" : "; zeros returned");
    if (!qualified && data != nullptr) std::memset(data, 0, static_cast<std::size_t>(bytes));
    return GT4GS_FLARE_READ_FAILED;
  }
  if (qualified) {
    if (completed_readback_ != request) return GT4GS_FLARE_READ_FAILED;
    if (readback_status_ == kReadbackGpuOwned && readback_bytes_ == 0)
      return GT4GS_FLARE_READ_GPU_OWNED;
    if (readback_status_ != gs_stream::kReadbackOk || readback_bytes_ != bytes)
      return GT4GS_FLARE_READ_FAILED;
  }
  const std::size_t copied = static_cast<std::size_t>(std::min<std::uint64_t>(bytes, readback_bytes_));
  if (data != nullptr) {
    std::memcpy(data, response_.data(), copied);
    if (copied < bytes) std::memset(data + copied, 0, static_cast<std::size_t>(bytes - copied));
  }
  return GT4GS_FLARE_READ_EXACT;
}

std::uint64_t QueueSource::PushReadFifoNoWait(std::uint32_t qwords, std::uint32_t flare_generation) {
  if (qwords == 0) return 0;
  std::uint64_t request = 0;
  {
    std::lock_guard lock(mutex_);
    request = ++pending_readback_;
  }
  ReadFifoPayload read{};
  read.qwords = qwords;
  read.reserved = flare_generation;
  read.request_id = request;
  const std::uint16_t flags = flare_generation != 0 ? gs_stream::kRecordFlagFlareGpuOnly : 0;
  if (!Push(static_cast<std::uint16_t>(RecordType::read_fifo), flags, &read, sizeof(read), true)) return 0;
  return request;
}

void QueueSource::PushReset(std::uint32_t kind, std::uint32_t path_mask) {
  ResetPayload reset{};
  reset.kind = kind;
  reset.path_mask = path_mask;
  Push(static_cast<std::uint16_t>(RecordType::reset), 0, &reset, sizeof(reset));
}

void QueueSource::PushControl(const ControlPayload &control) {
  Push(static_cast<std::uint16_t>(RecordType::control), 0, &control, sizeof(control));
}

void QueueSource::PushShutdown() {
  ControlPayload control{};
  control.kind = static_cast<std::uint32_t>(ControlKind::shutdown);
  Push(static_cast<std::uint16_t>(RecordType::control), 0, &control, sizeof(control));
  {
    std::lock_guard lock(mutex_);
    end_of_stream_ = true;
  }
  data_ready_.notify_all();
  space_free_.notify_all();
  vsync_done_.notify_all();
  readback_done_.notify_all();
}

void QueueSource::Abort(const std::string &why) {
  {
    std::lock_guard lock(mutex_);
    error_ = why;
    exited_ = true;
  }
  data_ready_.notify_all();
  space_free_.notify_all();
  vsync_done_.notify_all();
  readback_done_.notify_all();
}

Source::NextResult QueueSource::Next(Record &record, std::uint64_t *wait_us) {
  if (wait_us != nullptr) *wait_us = 0;
  std::unique_lock lock(mutex_);
  const auto record_ready = [&] { return !queue_.empty() || exited_ || end_of_stream_; };
  const bool blocked = timing_enabled_ && !record_ready();
  const auto wait_start = blocked ? Clock::now() : Clock::time_point{};
  data_ready_.wait(lock, record_ready);
  if (blocked) AddSample(timing_.consumer_idle, Clock::now() - wait_start);
  if (queue_.empty()) {
    if (!error_.empty()) return NextResult::Failed;
    return NextResult::End;
  }
  current_ = std::move(queue_.front());
  queue_.pop_front();
  queued_bytes_ -= current_.payload_bytes;
  record.type = current_.type;
  record.flags = current_.flags;
  record.payload_bytes = current_.payload_bytes;
  record.sequence = current_.sequence;
  record.payload = current_.payload.data();
  return NextResult::Record;
}

void QueueSource::Release() {
  {
    std::lock_guard lock(mutex_);
    current_ = {};
  }
  space_free_.notify_all();
}

void QueueSource::CompleteVsync() {
  {
    std::lock_guard lock(mutex_);
    ++vsyncs_done_;
  }
  vsync_done_.notify_all();
}

std::uint8_t *QueueSource::ResponseArea(std::uint64_t *capacity) {
  if (capacity != nullptr) *capacity = response_.size();
  return response_.data();
}

void QueueSource::CompleteReadback(std::uint64_t request_id, std::uint64_t bytes, std::uint32_t status) {
  {
    std::lock_guard lock(mutex_);
    // Readbacks complete synchronously on the replayer while their record is still current.
    if (timing_enabled_ && current_.async_readback_start != Clock::time_point{}) {
      AddSample(timing_.async_readback_reply, Clock::now() - current_.async_readback_start);
      current_.async_readback_start = {};
    }
    readback_bytes_ = std::min<std::uint64_t>(bytes, response_.size());
    readback_status_ = status;
    completed_readback_ = std::max(completed_readback_, request_id);
  }
  readback_done_.notify_all();
}

void QueueSource::PostEvent(std::uint16_t type, const void *payload, std::uint32_t bytes) {
  // The Windows consumer's events go back to the game process (READY, STATS, ERROR, ...). In process there is nobody
  // to hand them to: they are logged so that game.log keeps the same information the Windows session log has.
  const auto record_type = static_cast<gs_stream::RecordType>(type);
  if (record_type == gs_stream::RecordType::error && payload != nullptr &&
      bytes >= sizeof(gs_stream::ErrorPayload)) {
    const auto *error = static_cast<const gs_stream::ErrorPayload *>(payload);
    std::fprintf(stderr, "[gt4gs] ERROR %u%s: %s\n", error->code, error->fatal ? " (fatal)" : "", error->text);
    return;
  }
  std::fprintf(stderr, "[gt4gs] event %u (%u bytes)\n", type, bytes);
}

}  // namespace gt4gs
