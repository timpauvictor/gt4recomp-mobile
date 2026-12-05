// SPDX-License-Identifier: MIT
// Private accurate-FIFO trace. This file is included only by the generated EE copy.
#include "gs_stream/gs_stream_client.hpp"

#include <charconv>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>

namespace gt4::android_flare_trace {

struct TrialRoute {
    std::uint32_t object = 0;
    std::uint32_t address = 0;
};
inline thread_local TrialRoute pending_trial_route;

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

std::uint32_t read_limit() {
    static const std::uint32_t limit = [] {
        const char *value = std::getenv("GT4_FLARE_ORDERED_LIGHT_TRIAL");
        const char *extended = std::getenv("GT4_FLARE_EXTENDED_MEASUREMENT");
        if (!value || std::strcmp(value, "1") != 0 || !extended || std::strcmp(extended, "1") != 0)
            return kTraceGenerations;
        const char *full_session = std::getenv("GT4_FLARE_FULL_SESSION");
        if (full_session && std::strcmp(full_session, "1") == 0)
            return std::numeric_limits<std::uint32_t>::max();
        constexpr std::uint32_t default_limit = 4096;
        constexpr std::uint32_t maximum_test_limit = 8192;
        const char *override_limit = std::getenv("GT4_FLARE_MEASUREMENT_LIMIT");
        if (!override_limit)
            return default_limit;
        std::uint32_t result = 0;
        const char *end = override_limit + std::strlen(override_limit);
        const auto parsed = std::from_chars(override_limit, end, result);
        if (parsed.ec == std::errc{} && parsed.ptr == end && result >= default_limit && result <= maximum_test_limit)
            return result;
        std::fprintf(stderr, "gt4_flare_measurement_limit_invalid using=%u\n", default_limit);
        return default_limit;
    }();
    return limit;
}

[[maybe_unused]] void producer_route(std::uint32_t caller, std::uint32_t object, std::uint32_t address,
                                     std::uint32_t n2568, std::uint32_t f2600, std::uint32_t f2604,
                                     std::uint32_t f2608, std::uint32_t n2612, std::uint32_t n6216) {
    // This opt-in trial covers the observed light-only path. Other states use accurate FIFO.
    if (caller == 0x0033f140 && f2600 == 0 && f2604 == 0 && f2608 == 0 && n2612 > 0 && n6216 == 0) {
        pending_trial_route = {object, address};
    } else {
        pending_trial_route = {};
    }
    static thread_local std::uint32_t observations = 0;
    if (!enabled() || observations >= kTraceGenerations)
        return;
    ++observations;
    std::fprintf(stderr, "gt4_flare_pre_fifo observation=%u caller=%08x object=%08x dst=%08x "
                         "n2568=%u f2600=%u f2604=%u f2608=%u n2612=%u n6216=%u\n",
                 observations, caller, object, address, n2568, f2600, f2604, f2608, n2612, n6216);
}

[[maybe_unused]] void consumer_route(std::uint32_t caller, std::uint32_t object, std::uint32_t address) {
    if (trace.generation == 0 || trace.generation > kTraceGenerations)
        return;
    std::fprintf(stderr, "gt4_flare_consumer_family gen=%u caller=%08x object=%08x dst=%08x\n",
                 trace.generation, caller, object, address);
}

[[maybe_unused]] void emitted_ref(std::uint32_t address, std::uint32_t packet) {
    const auto offset = (address & 0x1fffffffu) - (trace.address & 0x1fffffffu);
    if (trace.generation == 0 || trace.generation > kTraceGenerations || offset >= kFlareTableBytes)
        return;
    std::fprintf(stderr, "gt4_flare_emitted_ref gen=%u ref=%08x packet=%08x offset=%u\n",
                 trace.generation, address, packet, offset);
}

[[maybe_unused]] void begin(std::uint32_t caller, std::uint32_t object, std::uint32_t address) {
    const TrialRoute route = pending_trial_route;
    pending_trial_route = {};
    if (!enabled() || !address)
        return;
    trace.pending = address;
    const auto limit = read_limit();
    if (trace.generation == 0 && limit == std::numeric_limits<std::uint32_t>::max() &&
        std::getenv("GT4_INPUT_REPLAY") && std::getenv("GT4_FLARE_TEST_HIGH_GENERATION")) {
        trace.generation = (1u << 14) - 16;
    }
    if (trace.generation < limit) {
        const bool trial = caller == 0x003b88ac && route.object == object && route.address == address;
        gs_stream::note_flare_table(address, {trace.generation + 1, trial});
    } else {
        gs_stream::note_flare_table(0, {});
    }
}

[[maybe_unused]] void complete() {
    if (!trace.pending)
        return;
    trace.address = trace.pending;
    trace.pending = 0;
    // Zero is reserved by the ordered FIFO protocol.
    if (trace.generation != std::numeric_limits<std::uint32_t>::max())
        ++trace.generation;
    if (trace.generation <= kTraceGenerations)
        std::fprintf(stderr, "gt4_flare_table gen=%" PRIu32 " base=%08" PRIx32 "\n",
                     trace.generation, trace.address);
}

[[maybe_unused]] void consumer(std::uint32_t caller, std::uint32_t address, std::uint32_t lane) {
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
