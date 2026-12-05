// SPDX-License-Identifier: MIT
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstdint>

namespace gt4::android_fifo_trace {
namespace {
bool enabled() {
    static const bool active = std::getenv("GT4_GS_FIFO_DIGEST") != nullptr;
    return active;
}

[[maybe_unused]] void wrapper(std::uint32_t caller, std::uint32_t destination) {
    std::fprintf(stderr, "gt4_fifo_wrapper caller=%08x dst=%08x\n", caller, destination & 0x1fffffffu);
}

[[maybe_unused]] void producer(std::uint32_t caller, std::uint32_t base, std::uint32_t psm,
                               std::uint32_t width, std::uint32_t height, std::uint32_t destination) {
    if (!enabled() || psm != 2 || !((width == 64 && (height == 32 || height == 64)) ||
                                     (width == 96 && height == 64)))
        return;
    using namespace std::chrono;
    const auto now = duration_cast<nanoseconds>(steady_clock::now().time_since_epoch()).count();
    std::fprintf(stderr, "gt4_fifo_producer caller=%08x sbp=%u dst=%08x width=%u height=%u time_ns=%lld\n",
                 caller, base >> 6, destination & 0x1fffffffu, width, height, static_cast<long long>(now));
}
}  // namespace
}  // namespace gt4::android_fifo_trace
