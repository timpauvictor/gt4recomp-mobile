// SPDX-License-Identifier: MIT
// Private accurate-FIFO trace. This file is included only by the generated EE copy.
#include "gs_stream/gs_stream_client.hpp"

#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace gt4::android_flare_trace {
namespace {
struct ProducerTrace {
    std::uint32_t pending = 0;
    std::uint32_t address = 0;
    std::uint32_t generation = 0;
};

constexpr std::uint32_t kTraceGenerations = 120;
constexpr std::uint32_t kFlareTableBytes = 2048;
constexpr std::uint32_t kFlareTableWidth = 64;
constexpr std::uint32_t kFlareConsumerReturnPc = 0x00497F78u;
thread_local ProducerTrace trace;

bool enabled() {
    static const bool active = [] {
        const char *value = std::getenv("GT4_FLARE_PRODUCER_TRACE");
        return value && std::strcmp(value, "1") == 0;
    }();
    return active;
}

void begin(std::uint32_t address) {
    if (!enabled() || !address)
        return;
    trace.pending = address;
    if (trace.generation < kTraceGenerations)
        gs_stream::note_flare_table(address, trace.generation + 1);
}

void complete() {
    if (!trace.pending)
        return;
    trace.address = trace.pending;
    trace.pending = 0;
    ++trace.generation;
    if (trace.generation <= kTraceGenerations)
        std::fprintf(stderr, "gt4_flare_table gen=%" PRIu32 " base=%08" PRIx32 "\n",
                     trace.generation, trace.address);
}

void consumer(std::uint32_t caller, std::uint32_t address, std::uint32_t lane) {
    if (caller != kFlareConsumerReturnPc || !trace.generation || trace.generation > kTraceGenerations)
        return;
    const std::uint32_t delta = address - trace.address;
    if (delta >= kFlareTableBytes || (delta & 15) != 0 || lane >= 4) {
        std::fprintf(stderr, "gt4_flare_unmatched gen=%" PRIu32 " ref=%08" PRIx32 " lane=%" PRIu32 "\n",
                     trace.generation, address, lane);
        return;
    }
    const std::uint32_t pixel = delta / 4 + lane;
    std::fprintf(stderr, "gt4_flare_consumer gen=%" PRIu32 " ref=%08" PRIx32
                 " lane=%" PRIu32 " x=%" PRIu32 " y=%" PRIu32 "\n",
                 trace.generation, address, lane, pixel % kFlareTableWidth, pixel / kFlareTableWidth);
}
}  // namespace
}  // namespace gt4::android_flare_trace
