// SPDX-License-Identifier: GPL-3.0+
//
// GT4Recomp private Android test build (PCSX2-tainted, GPL). NOT distributed. See replayer.h.
//
// Ported from the owner's fork frontend (gt4recomp-gs, pcsx2/GSStreamReplayer.cpp, GPL-3.0+); the per-record work is
// kept as it is there, minus the Windows window thread, the OSD overlay and the swap-chain statistics.

#include "gt4gs_replayer.h"

#include "common/Console.h"
#include "common/SHA256.h"
#include "common/Timer.h"

#include "GS.h"
#include "GS/GS.h"
#include "GS/Renderers/HW/GSTextureCache.h"
#include "GS/GSDumpBundle.h"
#include "GS/Renderers/Vulkan/GSVulkanWaitTiming.h"
#ifdef ENABLE_VULKAN
#include "GS/Renderers/Vulkan/GSDeviceVK.h"
#endif
#include "GSDumpReplayer.h"
#include "Gif_Unit.h"
#include "Host.h"
#include "MTGS.h"
#include "PerformanceMetrics.h"
#include "R3000A.h"
#include "R5900.h"
#include "VMManager.h"
#include "VUmicro.h"
#include "Vif_Dma.h"

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <string>
#include <string_view>
#include <vector>
#include <unistd.h>

void GSBeginFlarePacketTrace(u32 generation, u32 pixel, u32 qwords);

#include "gt4gs_host.h"
#include "gt4gs_hud.h"
#include "gt4gs_queue.h"

// The CPU provider object (defined at the end of this file; the VMManager hook names it at global scope).
extern R5900cpu Gt4gsStreamCpu;

namespace proto = gs_stream;

namespace gt4gs {
namespace {

// Privileged register offsets inside the 8 KiB block.
constexpr u32 kPmode = 0x0000;
constexpr u32 kDispfb1 = 0x0070;
constexpr u32 kDispfb2 = 0x0090;
constexpr u32 kCsr = 0x1000;
constexpr u32 kImr = 0x1010;
constexpr u32 kCsrFieldBit = 0x2000;
constexpr u32 kStatsEveryVsyncs = 300;
constexpr u32 kParityDumpPollVsyncs = 15;
constexpr u32 kParityDumpFrames = 30;
constexpr u32 kTransferRegisterFirst = 0x50;  // BITBLTBUF
constexpr u32 kTransferRegisterLast = 0x52;   // TRXREG
constexpr u32 kTransferDirection = 0x53;     // TRXDIR
constexpr u32 kTracedFifoQwords = 128;
constexpr u64 kDisplayAspectGame = 0;
constexpr u64 kDisplayAspectFill = 1;
constexpr u32 kErrorCodeBadArgument = 7;

QueueSource *s_source = nullptr;
std::string s_renderer_name;
std::string s_version;

bool s_started = false;
bool s_finished = false;
bool s_running = false;
int s_exit_code = 1;

u64 s_display_aspect_mode = kDisplayAspectGame;
bool s_registers_written = false;
bool s_display_field = false;
std::vector<u8> s_gif_parts;
u8 s_gif_parts_path = 0;
std::vector<u8> s_readback_buffer;
std::vector<u32> s_snapshot_pixels;
std::string s_parity_dump_request;
u64 s_readback_setup_ns = 0;

bool FlareTraceQuiet() {
  static const bool quiet = std::getenv("GT4_FLARE_TRACE_QUIET") != nullptr;
  return quiet;
}

bool TraceFifoIdentity() {
  static const bool enabled = [] {
    const char *value = std::getenv("GT4_GS_FIFO_DIGEST");
    return value && std::strcmp(value, "1") == 0;
  }();
  return enabled;
}

// GIF tag scanner per path: follows PACKED/REGLIST/IMAGE tags across records and copies A+D writes to BITBLTBUF,
// TRXPOS and TRXREG (0x50-0x52) into vif1.transfer_registers, as Gif_HandlerAD does on the EE side.
// TRXDIR also timestamps the local-to-host setup seen by the bridge when the FIFO identity trace is enabled.
struct GifTransferRegisterScanner {
  u32 loops_left = 0;
  u32 registers = 0;
  u32 register_index = 0;
  u64 descriptors = 0;
  u32 format = 0;
  u64 words_left = 0;

  void Scan(const u8 *data, u32 bytes) {
    for (u32 at = 0; at + 16 <= bytes; at += 16) {
      const u8 *qword = data + at;
      u64 low, high;
      std::memcpy(&low, qword, 8);
      std::memcpy(&high, qword + 8, 8);
      if (loops_left == 0) {
        loops_left = static_cast<u32>(low & 0x7FFF);
        format = static_cast<u32>((low >> 58) & 3);
        registers = static_cast<u32>((low >> 60) & 0xF);
        if (registers == 0) registers = 16;
        descriptors = high;
        register_index = 0;
        words_left = static_cast<u64>(loops_left) * registers;
        continue;
      }
      if (format == 0) {
        const u32 descriptor = static_cast<u32>((descriptors >> (4 * register_index)) & 0xF);
        if (descriptor == 0xE) {
          const u32 address = static_cast<u32>(high & 0xFF);
          if (address >= kTransferRegisterFirst && address <= kTransferRegisterLast) {
            vif1.transfer_registers[address - kTransferRegisterFirst] = low;
            s_readback_setup_ns = 0;
          } else if (address == kTransferDirection && TraceFifoIdentity()) {
            s_readback_setup_ns = (low & 3) == 1 ? GSVulkanWaitTiming::MonotonicNanoseconds() : 0;
          }
        }
        if (++register_index == registers) {
          register_index = 0;
          --loops_left;
        }
      } else if (format == 1) {
        words_left = words_left > 2 ? words_left - 2 : 0;
        if (words_left == 0) loops_left = 0;
      } else {
        --loops_left;
      }
    }
  }
};
GifTransferRegisterScanner s_transfer_scanners[3];
u64 s_gif_interleaved = 0;

u64 s_frame = 0;
u64 s_records = 0;
u64 s_bytes = 0;
u64 s_readbacks = 0;
u64 s_gif_bytes = 0;
u64 s_report_frame = 0;

void PostError(proto::ErrorCode code, bool fatal, const std::string &text) {
  Console.Error("(gt4gs) %s%s", text.c_str(), fatal ? " (fatal)" : "");
  proto::ErrorPayload payload{};
  payload.code = static_cast<u32>(code);
  payload.fatal = fatal ? 1 : 0;
  std::strncpy(payload.text, text.c_str(), sizeof(payload.text) - 1);
  if (s_source != nullptr) s_source->PostEvent(static_cast<u16>(proto::RecordType::error), &payload, sizeof(payload));
}

const char *ReadbackModeName() {
  switch (EmuConfig.GS.HWDownloadMode) {
    case GSHardwareDownloadMode::Enabled: return "accurate";
    case GSHardwareDownloadMode::EnabledForceFull: return "accurate, full";
    case GSHardwareDownloadMode::NoReadbacks: return "no GPU readbacks";
    case GSHardwareDownloadMode::Unsynchronized: return "unsynchronized";
    case GSHardwareDownloadMode::Disabled: return "disabled";
  }
  return "unknown";
}

void PostStats() {
  const double frames = static_cast<double>(std::max<u64>(1, s_frame - s_report_frame));
  Console.WriteLn("(gt4gs) vsync %llu: stream %.0f bytes/frame; readbacks (%s) %llu; GS thread %.3f ms/frame (%.1f%%); GPU "
                  "%.3f ms (%.1f%%); HUD %s",
                  static_cast<unsigned long long>(s_frame), (s_bytes - 0) / frames, ReadbackModeName(),
                  static_cast<unsigned long long>(s_readbacks), PerformanceMetrics::GetGSThreadAverageTime(),
                  PerformanceMetrics::GetGSThreadUsage(), PerformanceMetrics::GetGPUAverageTime(),
                  PerformanceMetrics::GetGPUUsage(),
                  HudMode() == 0 ? "off" : (HudMode() == 1 ? "fps only" : "full"));
  s_report_frame = s_frame;
}

void Finish(int exit_code, bool post_exiting) {
  if (s_finished) return;
  s_finished = true;
  s_running = false;
  s_exit_code = exit_code;
  if (MTGS::IsOpen()) MTGS::WaitGS(false, false, false);
  if (s_source != nullptr && post_exiting) {
    PostStats();
    s_source->SetStateBits(proto::kStateExiting);
    proto::ExitingPayload exiting{};
    exiting.exit_code = static_cast<u32>(exit_code);
    s_source->PostEvent(static_cast<u16>(proto::RecordType::exiting), &exiting, sizeof(exiting));
  }
  Console.WriteLn("(gt4gs) finished: %llu vsyncs, %llu records, %llu bytes (%llu GIF bytes), %llu readbacks; exit code %d",
                  static_cast<unsigned long long>(s_frame), static_cast<unsigned long long>(s_records),
                  static_cast<unsigned long long>(s_bytes), static_cast<unsigned long long>(s_gif_bytes),
                  static_cast<unsigned long long>(s_readbacks), exit_code);
  Host::RequestVMShutdown(false, false, false);
}

void HardReset() {
  if (MTGS::IsOpen()) MTGS::WaitGS(false, false, false);
  std::memset(g_RealGSMem, 0, sizeof(g_RealGSMem));
  CSRreg.Reset();
  GSIMR.reset();
  s_display_field = false;
  s_registers_written = false;
  s_gif_parts.clear();
  s_readback_setup_ns = 0;
  for (GifTransferRegisterScanner &scanner : s_transfer_scanners) scanner = {};
  std::memset(vif1.transfer_registers, 0, sizeof(vif1.transfer_registers));
  MTGS::ResetGS(true);
}

void SendGif(u8 path, const u8 *data, u32 bytes) {
  if (bytes == 0) return;
  const GIF_PATH gif_path = static_cast<GIF_PATH>(path - 1);
  for (u32 other = 0; other < 3; ++other) {
    if (other != static_cast<u32>(path - 1) && s_transfer_scanners[other].loops_left != 0) {
      ++s_gif_interleaved;
      break;
    }
  }
  s_transfer_scanners[path - 1].Scan(data, bytes);
  Gif_Path &unit_path = gifUnit.gifPath[gif_path];
  unit_path.CopyGSPacketData(const_cast<u8 *>(data), bytes);
  GS_Packet packet;
  packet.offset = unit_path.curOffset;
  packet.size = bytes;
  unit_path.curOffset += bytes;
  Gif_AddCompletedGSPacket(packet, gif_path);
  s_gif_bytes += bytes;
}

bool DoGif(const Record &record) {
  proto::GifPayload gif;
  if (record.payload_bytes < sizeof(gif)) return false;
  std::memcpy(&gif, record.payload, sizeof(gif));
  if (gif.path < 1 || gif.path > 3 || (gif.bytes % 16) != 0 || sizeof(gif) + gif.bytes > record.payload_bytes) return false;
  const u8 *data = record.payload + sizeof(gif);
  if ((record.flags & proto::kRecordFlagMore) || !s_gif_parts.empty()) {
    if (!s_gif_parts.empty() && s_gif_parts_path != gif.path) return false;
    s_gif_parts_path = gif.path;
    s_gif_parts.insert(s_gif_parts.end(), data, data + gif.bytes);
    if (record.flags & proto::kRecordFlagMore) return true;
    SendGif(gif.path, s_gif_parts.data(), static_cast<u32>(s_gif_parts.size()));
    s_gif_parts.clear();
    return true;
  }
  if (gif.path == 1 && gif.reserved1 != 0) {
    const u32 pixel = gif.reserved0[0] | (static_cast<u32>(gif.reserved0[1]) << 8);
    if (pixel < proto::kFlareTablePixels) {
      if (!FlareTraceQuiet()) {
        u64 hash = 0xCBF29CE484222325ull;
        for (u32 i = 0; i < gif.bytes; ++i) {
          hash ^= data[i];
          hash *= 0x100000001B3ull;
        }
        __android_log_print(ANDROID_LOG_INFO, "GT4VulkanTiming",
                            "gs_flare_path1 generation=%u pixel=%u qwords=%u fnv=%016" PRIx64,
                            gif.reserved1, pixel, gif.bytes / 16u, static_cast<uint64_t>(hash));
      }
      static const bool trace_draw = std::getenv("GT4_FLARE_TRACE_DRAW") != nullptr ||
                                     std::getenv("GT4_FLARE_GPU_SHADER") != nullptr;
      if (trace_draw) {
        const u32 generation = gif.reserved1;
        const u32 qwords = gif.bytes / 16u;
        MTGS::RunOnGSThread([generation, pixel, qwords]() { GSBeginFlarePacketTrace(generation, pixel, qwords); });
        SendGif(gif.path, data, gif.bytes);
        MTGS::RunOnGSThread([]() { GSBeginFlarePacketTrace(0, 0, 0); });
        return true;
      }
    }
  }
  SendGif(gif.path, data, gif.bytes);
  return true;
}

bool DoPriv(const Record &record) {
  proto::PrivPayload priv;
  if (record.payload_bytes < sizeof(priv)) return false;
  std::memcpy(&priv, record.payload, sizeof(priv));
  if (priv.address < proto::kPrivilegedBase || priv.address >= proto::kPrivilegedBase + proto::kPrivilegedBytes ||
      (priv.address & 7) != 0)
    return false;
  const u32 offset = priv.address - proto::kPrivilegedBase;
  if (offset == kCsr) {
    if (priv.value & 0x200) {
      // Same effect as a CSR RESET written by the EE.
      std::memset(g_RealGSMem, 0, sizeof(g_RealGSMem));
      GSIMR.reset();
      CSRreg.Reset();
      MTGS::ResetGS(false);
    }
    GSCSRr &= ~static_cast<u32>(priv.value & 0x1F);
    return true;
  }
  if (offset == kImr) {
    GSIMR._u32 = (static_cast<u32>(priv.value) & 0x1f00) | 0x6000;
    return true;
  }
  std::memcpy(PS2MEM_GS + offset, &priv.value, sizeof(priv.value));
  if (offset == kPmode || offset == kDispfb1 || offset == kDispfb2) s_registers_written = true;
  return true;
}

void PollParityDumpRequest() {
  if (s_parity_dump_request.empty() || s_frame % kParityDumpPollVsyncs != 0 ||
      unlink(s_parity_dump_request.c_str()) != 0)
    return;

  s_parity_dump_request.clear();
  const u64 trigger_frame = s_frame;
  u32 frames = kParityDumpFrames;
  if (const char* value = std::getenv("GT4_GS_PARITY_DUMP_FRAMES"); value && *value) {
    char* end = nullptr;
    const unsigned long requested = std::strtoul(value, &end, 10);
    if (*end == '\0' && requested >= 1 && requested <= 240)
      frames = static_cast<u32>(requested);
  }
  MTGS::RunOnGSThread([trigger_frame, frames]() {
    const std::string base = GSGetBaseSnapshotFilename();
    if (GSIsDumpRecording() || !GSQueueSnapshot(base + ".png", frames)) {
      Console.Warning("(gt4gs) parity dump request refused at stream VSync %llu",
                      static_cast<unsigned long long>(trigger_frame));
      return;
    }
    Console.WriteLn("(gt4gs) parity dump queued after stream VSync %llu: %s",
                    static_cast<unsigned long long>(trigger_frame), GSDumpBundle::ZipPath(base).c_str());
  });
}

struct FrameHashRange {
  u64 first = 0;
  u64 last = 0;
};

FrameHashRange LiveHashRange() {
  const char *setting = std::getenv("GT4_GS_LIVE_HASH_RANGE");
  if (!setting || !*setting) return {};
  const std::string_view text(setting);
  const auto delimiter = text.find(':');
  FrameHashRange range;
  if (delimiter != text.npos) {
    const char *separator = text.data() + delimiter;
    const char *end = text.data() + text.size();
    const auto first = std::from_chars(text.data(), separator, range.first);
    const auto last = std::from_chars(separator + 1, end, range.last);
    if (first.ec == std::errc{} && first.ptr == separator && last.ec == std::errc{} && last.ptr == end &&
        range.first > 0 && range.last >= range.first && range.last - range.first < 240) {
      return range;
    }
  }
  Console.Warning("(gt4gs) GT4_GS_LIVE_HASH_RANGE expects first:last with at most 240 frames");
  return {};
}

void HashLiveFrame(u64 frame) {
  static const FrameHashRange range = LiveHashRange();
  if (frame < range.first || frame > range.last) return;

  u32 width = 0, height = 0;
  std::vector<u32> pixels;
  if (!MTGS::SaveMemorySnapshot(0, 0, false, true, &width, &height, &pixels) || width == 0 || height == 0 ||
      pixels.size() != static_cast<size_t>(width) * height) {
    __android_log_print(ANDROID_LOG_ERROR, "GT4VulkanTiming", "gs_live_frame frame=%" PRIu64 " snapshot_failed",
                        static_cast<uint64_t>(frame));
    return;
  }
  const std::string hash = SHA256Digest::HashHex(pixels.data(), pixels.size() * sizeof(pixels[0]));
  __android_log_print(ANDROID_LOG_INFO, "GT4VulkanTiming", "gs_live_frame frame=%" PRIu64 " size=%ux%u sha256=%s",
                      static_cast<uint64_t>(frame), width, height, hash.c_str());
}

bool DoVsync(const Record &record) {
  proto::VsyncPayload vsync;
  if (record.payload_bytes < sizeof(vsync)) return false;
  std::memcpy(&vsync, record.payload, sizeof(vsync));
  s_display_field = (vsync.flags & proto::kVsyncFlagFieldValid) ? (vsync.field != 0) : !s_display_field;
  if (s_display_field)
    GSCSRr |= kCsrFieldBit;
  else
    GSCSRr &= ~kCsrFieldBit;
  MTGS::PostVsyncStart(s_registers_written);
  s_registers_written = false;
  ++s_frame;
  if (s_source != nullptr) {
    QueueSource *source = s_source;
    MTGS::RunOnGSThread([source]() { source->CompleteVsync(); });
  }
  HashLiveFrame(s_frame);
  PollParityDumpRequest();
  VMManager::Internal::VSyncOnCPUThread();
  Host::PumpMessagesOnCPUThread();
  if (s_source != nullptr && (s_frame % kStatsEveryVsyncs) == 0) PostStats();
  return true;
}

void PublishFifoReply(const proto::ReadFifoPayload &read, u64 bytes, u32 status) {
  if (s_source == nullptr) return;
  if (bytes != 0) {
    u64 capacity = 0;
    u8 *response = s_source->ResponseArea(&capacity);
    if (response == nullptr || bytes > capacity) {
      PostError(proto::ErrorCode::bad_record, false,
                "READ_FIFO of " + std::to_string(read.qwords) + " qwords exceeds the response area");
      s_source->CompleteReadback(read.request_id, 0, proto::kReadbackFailed);
      return;
    }
    std::memcpy(response, s_readback_buffer.data(), static_cast<size_t>(bytes));
  }
  s_source->CompleteReadback(read.request_id, bytes, status);
}

bool CanOwnFlareVisibility(u32 generation) {
#ifdef ENABLE_VULKAN
  return generation != 0 &&
         std::getenv("GT4_FLARE_GPU_SNAPSHOT") != nullptr &&
         GSConfig.UpscaleMultiplier == 2.0f &&
         g_gs_device && g_gs_device->GetRenderAPI() == RenderAPI::Vulkan &&
         GSDeviceVK::GetInstance()->HasQualifiedFlarePipelines();
#else
  (void)generation;
  return false;
#endif
}

bool DoQualifiedFlareRead(const proto::ReadFifoPayload &read) {
  if (read.qwords != kTracedFifoQwords || read.reserved == 0) return false;
  if (EmuConfig.GS.HWDownloadMode != GSHardwareDownloadMode::Enabled) {
    PublishFifoReply(read, 0, proto::kReadbackFailed);
    return true;
  }

  const u64 bytes = static_cast<u64>(read.qwords) * 16;
  s_readback_buffer.assign(static_cast<size_t>(bytes) + 16, 0);
  bool gpu_owned = false;
  MTGS::RunOnGSThread([&read, &gpu_owned]() {
    const bool can_own = CanOwnFlareVisibility(read.reserved);
    if (can_own)
      GSTextureCache::BeginFlareRead(read.reserved, true);
    GSInitAndReadFIFO(s_readback_buffer.data(), read.qwords);
    if (can_own)
      gpu_owned = GSTextureCache::EndGpuOnlyFlareRead(s_readback_buffer.data());
  });
  MTGS::WaitGS(false, false, false);
  PublishFifoReply(read, gpu_owned ? 0 : bytes, gpu_owned ? kReadbackGpuOwned : proto::kReadbackOk);
  return true;
}

bool DoReadFifo(const Record &record) {
  proto::ReadFifoPayload read;
  if (record.payload_bytes < sizeof(read)) return false;
  std::memcpy(&read, record.payload, sizeof(read));
  ++s_readbacks;
  if ((record.flags & kRecordFlagFlareQualified) != 0)
    return DoQualifiedFlareRead(read);
  if ((record.flags & proto::kRecordFlagFlareGpuOnly) != 0) {
    if (read.qwords != kTracedFifoQwords || read.reserved == 0) return false;
    const u32 generation = read.reserved;
    MTGS::RunOnGSThread([generation]() {
      std::array<u8, (kTracedFifoQwords + 1) * 16> ignored{};
      GSTextureCache::BeginFlareRead(generation, true);
      GSInitAndReadFIFO(ignored.data(), kTracedFifoQwords);
      GSTextureCache::EndGpuOnlyFlareRead(ignored.data());
    });
    if (s_source != nullptr)
      s_source->CompleteReadback(read.request_id, 0, proto::kReadbackOk);
    return true;
  }
  const u64 bytes = static_cast<u64>(read.qwords) * 16;
  // One extra quadword: some transfers write past the requested size (as in the dump replayer).
  s_readback_buffer.resize(static_cast<size_t>(bytes) + 16);
  const u64 trace_begin = GSVulkanWaitTiming::Enabled() ? GSVulkanWaitTiming::MonotonicNanoseconds() : 0;
  const u64 setup_ns = s_readback_setup_ns;
  s_readback_setup_ns = 0;
  const bool snapshot = read.reserved != 0 && read.qwords == kTracedFifoQwords &&
                        std::getenv("GT4_FLARE_GPU_SNAPSHOT") != nullptr;
  if (snapshot) {
    const u32 generation = read.reserved;
    MTGS::RunOnGSThread([generation]() { GSTextureCache::BeginFlareRead(generation); });
  }
  MTGS::InitAndReadFIFO(s_readback_buffer.data(), read.qwords);
  if (snapshot)
    MTGS::RunOnGSThread([]() { GSTextureCache::BeginFlareRead(0); });
  if (snapshot && !FlareTraceQuiet()) {
    // Encode the candidate row lengths in one log record.
    std::string prefixes;
    prefixes.reserve(64 * 16);
    constexpr char hex[] = "0123456789abcdef";
    u64 hash = 0xCBF29CE484222325ull;
    for (u32 x = 0; x < 64; ++x) {
      hash ^= s_readback_buffer[x * 4];
      hash *= 0x100000001B3ull;
      for (int shift = 60; shift >= 0; shift -= 4)
        prefixes += hex[(hash >> shift) & 0xFu];
    }
    __android_log_print(ANDROID_LOG_INFO, "GT4VulkanTiming",
                        "gs_flare_reply_prefix generation=%u red_fnv=%s", read.reserved, prefixes.c_str());
  }
  if (read.reserved != 0 && read.qwords == kTracedFifoQwords && !FlareTraceQuiet()) {
    const std::string hash = SHA256Digest::HashHex(s_readback_buffer.data(), static_cast<size_t>(bytes));
    __android_log_print(ANDROID_LOG_INFO, "GT4VulkanTiming",
                        "gs_flare_read generation=%u request=%" PRIu64 " qwords=%u sha256=%s",
                        read.reserved, static_cast<uint64_t>(read.request_id), read.qwords, hash.c_str());
  }
  if (trace_begin != 0) {
    const u64 trace_end = GSVulkanWaitTiming::MonotonicNanoseconds();
    __android_log_print(ANDROID_LOG_INFO, "GT4VulkanTiming",
                        "gs_fifo frame=%" PRIu64 " qwords=%u begin_ns=%" PRIu64 " end_ns=%" PRIu64,
                        static_cast<uint64_t>(s_frame), read.qwords, static_cast<uint64_t>(trace_begin),
                        static_cast<uint64_t>(trace_end));
    if (TraceFifoIdentity() &&
        (read.qwords == kTracedFifoQwords || read.qwords == 256 || read.qwords == 512 || read.qwords == 768)) {
      const std::string hash = SHA256Digest::HashHex(s_readback_buffer.data(), static_cast<size_t>(bytes));
      __android_log_print(ANDROID_LOG_INFO, "GT4VulkanTiming",
                          "gs_fifo_identity request=%" PRIu64 " begin_ns=%" PRIu64 " setup_ns=%" PRIu64 " sha256=%s",
                          static_cast<uint64_t>(read.request_id), static_cast<uint64_t>(trace_begin),
                          static_cast<uint64_t>(setup_ns), hash.c_str());
    }
  }
  const u32 status = (EmuConfig.GS.HWDownloadMode == GSHardwareDownloadMode::Disabled && GSIsHardwareRenderer())
                         ? proto::kReadbackZeroFilled
                         : proto::kReadbackOk;
  PublishFifoReply(read, bytes, status);
  return true;
}

bool DoReset(const Record &record) {
  proto::ResetPayload reset;
  if (record.payload_bytes < sizeof(reset)) return false;
  std::memcpy(&reset, record.payload, sizeof(reset));
  if (reset.kind == static_cast<u32>(proto::ResetKind::gs_hard)) {
    HardReset();
    return true;
  }
  if (reset.kind == static_cast<u32>(proto::ResetKind::gif_paths)) {
    // Protocol bit N = path N; GSState::SoftReset bit 0 = PATH1, bit 1 = PATH2, bit 2 = PATH3.
    const u32 mask = (reset.path_mask >> 1) & 7;
    s_gif_parts.clear();
    s_readback_setup_ns = 0;
    for (u32 path = 0; path < 3; ++path) {
      if (mask & (1u << path)) s_transfer_scanners[path] = {};
    }
    MTGS::RunOnGSThread([mask]() { GSgifSoftReset(mask); });
    return true;
  }
  return false;
}

void DoSnapshot(u64 id, u32 width, u32 height) {
  u32 out_width = 0, out_height = 0;
  s_snapshot_pixels.clear();
  const bool aspect_correct = (GSConfig.ScreenshotSize != GSScreenshotSize::InternalResolutionUncorrected);
  if (!MTGS::SaveMemorySnapshot(width, height, aspect_correct, true, &out_width, &out_height, &s_snapshot_pixels)) {
    PostError(proto::ErrorCode::device_failure, false, "snapshot failed (no frame to read)");
    return;
  }
  const u64 bytes = static_cast<u64>(out_width) * out_height * 4;
  u64 capacity = 0;
  u8 *response = s_source != nullptr ? s_source->ResponseArea(&capacity) : nullptr;
  if (response == nullptr || bytes > capacity || s_snapshot_pixels.size() * 4 < bytes) {
    PostError(proto::ErrorCode::internal, false,
              "snapshot " + std::to_string(out_width) + "x" + std::to_string(out_height) + " does not fit");
    return;
  }
  std::memcpy(response, s_snapshot_pixels.data(), static_cast<size_t>(bytes));
  proto::SnapshotDonePayload done{id, out_width, out_height, 0, bytes};
  s_source->PostEvent(static_cast<u16>(proto::RecordType::snapshot_done), &done, sizeof(done));
}

void SetDisplayAspect(u64 mode) {
  s_display_aspect_mode = mode;
  MTGS::RunOnGSThread([fill = (mode == kDisplayAspectFill)]() {
    EmuConfig.CurrentAspectRatio = fill ? AspectRatioType::Stretch : GSConfig.AspectRatio;
  });
}

void DoDisplayAspect(const proto::ControlPayload &control) {
  const u64 mode = control.args[0];
  if (mode != kDisplayAspectGame && mode != kDisplayAspectFill) {
    PostError(static_cast<proto::ErrorCode>(kErrorCodeBadArgument), false,
              "CONTROL display_aspect mode " + std::to_string(mode) + " is not 0 or 1");
    return;
  }
  Console.WriteLn("(gt4gs) display_aspect %s from frame %llu", mode == kDisplayAspectFill ? "fill" : "game aspect",
                  static_cast<unsigned long long>(s_frame));
  SetDisplayAspect(mode);
}

bool DoControl(const Record &record) {
  proto::ControlPayload control;
  if (record.payload_bytes < sizeof(control)) return false;
  std::memcpy(&control, record.payload, sizeof(control));
  if (control.kind == 7) {  // protocol 1.3 display_aspect
    DoDisplayAspect(control);
    return true;
  }
  switch (static_cast<proto::ControlKind>(control.kind)) {
    case proto::ControlKind::shutdown:
      Console.WriteLn("(gt4gs) CONTROL shutdown");
      Finish(0, true);
      return true;

    case proto::ControlKind::attach_window: {
      const u32 width = static_cast<u32>(control.args[1]);
      const u32 height = static_cast<u32>(control.args[2]);
      Console.WriteLn("(gt4gs) CONTROL attach_window %llu %ux%u", static_cast<unsigned long long>(control.args[0]),
                      width, height);
      host::ApplyWindowSize(width, height);
      return true;
    }

    case proto::ControlKind::resize: {
      const u32 width = static_cast<u32>(control.args[0]);
      const u32 height = static_cast<u32>(control.args[1]);
      if (width == 0 || height == 0 || width > 16384 || height > 16384) {
        Console.WriteLn("(gt4gs) CONTROL resize %ux%u ignored", width, height);
        return true;
      }
      host::ApplyWindowSize(width, height);
      return true;
    }

    case proto::ControlKind::snapshot:
      DoSnapshot(control.args[0], static_cast<u32>(control.args[1]), static_cast<u32>(control.args[2]));
      return true;

    case proto::ControlKind::reload_config:
      PostError(proto::ErrorCode::unsupported_record, false, "CONTROL reload_config is not supported");
      return true;

    case proto::ControlKind::cursor:
      // No cursor over the picture on Android.
      return true;
  }
  PostError(proto::ErrorCode::unsupported_record, false, "unknown CONTROL kind " + std::to_string(control.kind));
  return true;
}

bool Process(const Record &record) {
  switch (static_cast<proto::RecordType>(record.type)) {
    case proto::RecordType::gif: return DoGif(record);
    case proto::RecordType::priv: return DoPriv(record);
    case proto::RecordType::vsync: return DoVsync(record);
    case proto::RecordType::read_fifo: return DoReadFifo(record);
    case proto::RecordType::reset: return DoReset(record);
    case proto::RecordType::control: return DoControl(record);
    case proto::RecordType::osd_stats:
      return record.payload_bytes >= sizeof(proto::OsdStatsPayload);
    case proto::RecordType::state_save:
    case proto::RecordType::state_load:
    case proto::RecordType::aux_frame_begin:
    case proto::RecordType::aux_frame_end:
      PostError(proto::ErrorCode::unsupported_record, false, "reserved record type");
      return true;
    default: return false;
  }
}

void Start() {
  s_started = true;
  s_parity_dump_request.clear();
  const char *const parity_dump = std::getenv("GT4_GS_PARITY_DUMP");
  if (parity_dump && std::strcmp(parity_dump, "1") == 0)
    s_parity_dump_request = std::string(host::DataRoot()) + "/gt4-parity-dump.request";
  HardReset();
  SetDisplayAspect(kDisplayAspectGame);
  Console.WriteLn("(gt4gs) stream started (renderer %s)", s_renderer_name.c_str());
}

void ExecuteRecords() {
  if (s_finished) return;
  if (!s_started) Start();
  s_running = true;
  Record record;
  while (s_running) {
    u64 wait_us = 0;
    const Source::NextResult result = s_source->Next(record, &wait_us);
    if (result == Source::NextResult::End) {
      Finish(0, false);
      break;
    }
    if (result == Source::NextResult::PeerExited) {
      Console.Warning("(gt4gs) the game went away; stopping");
      Finish(4, false);
      break;
    }
    if (result == Source::NextResult::Failed) {
      Console.Error("(gt4gs) stream error: %s", s_source->LastError());
      PostError(proto::ErrorCode::internal, true, s_source->LastError());
      Finish(5, true);
      break;
    }

    ++s_records;
    s_bytes += proto::record_size(record.payload_bytes);
    const bool ok = Process(record);
    const bool shutdown = s_finished;
    if (!shutdown) s_source->Release();
    if (!ok) {
      PostError(proto::ErrorCode::bad_record, true,
                "malformed record type " + std::to_string(record.type) + " (sequence " +
                    std::to_string(record.sequence) + ", " + std::to_string(record.payload_bytes) + " bytes)");
      Finish(3, true);
      break;
    }
    if (shutdown) break;
    if (VMManager::Internal::IsExecutionInterrupted()) break;
  }
  s_running = false;
}

// The CPU provider the VM runs: the whole "CPU" is the record loop above.
void CpuReserve() {}
void CpuShutdown() {}
void CpuReset() {}
void CpuStep() {}
void CpuExitExecution() { s_running = false; }
void CpuCancelInstruction() {}
void CpuClear(u32, u32) {}
void CpuExecute() { ExecuteRecords(); }

}  // namespace

void SetStream(QueueSource *source, const char *renderer_name, const char *version) {
  s_source = source;
  s_renderer_name = renderer_name != nullptr ? renderer_name : "";
  s_version = version != nullptr ? version : "";
  s_started = s_finished = s_running = false;
  s_exit_code = 1;
}

bool IsActive() { return s_source != nullptr; }

bool Initialize(Error *error) {
  if (s_source == nullptr) {
    Error::SetString(error, "gt4gs: no stream prepared");
    return false;
  }
  Console.WriteLn("(gt4gs) in-process stream, serial %s", s_source->Serial().c_str());
  Cpu = &Gt4gsStreamCpu;
  psxCpu = &psxInt;
  CpuVU0 = &CpuIntVU0;
  CpuVU1 = &CpuIntVU1;
  return true;
}

void Shutdown() {
  Console.WriteLn("(gt4gs) Shutting down.");
  Cpu = nullptr;
  psxCpu = nullptr;
  CpuVU0 = nullptr;
  CpuVU1 = nullptr;
}

std::string GetSerial() { return s_source != nullptr ? s_source->Serial() : std::string(); }

u64 GetFrameNumber() { return s_frame; }

int GetExitCode() { return s_exit_code; }

void ReportFatal(u32 code, const char *text) {
  if (s_source == nullptr) return;
  PostError(static_cast<proto::ErrorCode>(code), true, text != nullptr ? text : "fatal error");
  s_source->SetStateBits(proto::kStateExiting);
}

R5900cpu MakeStreamCpu() {
  static R5900cpu cpu = {CpuReserve, CpuShutdown, CpuReset, CpuStep, CpuExecute, CpuExitExecution, CpuCancelInstruction,
                         CpuClear};
  return cpu;
}

}  // namespace gt4gs

// Referenced by the VMManager hook (pcsx2/VMManager.cpp, patched for this private build). Global scope: the hook header
// declares it outside any namespace.
R5900cpu Gt4gsStreamCpu = gt4gs::MakeStreamCpu();
