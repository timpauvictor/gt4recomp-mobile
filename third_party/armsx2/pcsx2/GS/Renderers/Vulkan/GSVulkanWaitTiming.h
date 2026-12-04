// SPDX-License-Identifier: GPL-3.0+

#pragma once
#include <cstdint>

#ifdef __ANDROID__
#include <android/log.h>
#include <cinttypes>
#include <cstdlib>
#include <time.h>
#endif

namespace GSVulkanWaitTiming
{
#ifdef __ANDROID__
inline bool Enabled()
{
	static const bool enabled = [] {
		const char* value = std::getenv("GT4_VULKAN_WAIT_TIMING");
		return value && value[0] == '1' && value[1] == '\0';
	}();
	return enabled;
}

inline uint64_t MonotonicNanoseconds()
{
	timespec now{};
	if (clock_gettime(CLOCK_MONOTONIC, &now) != 0)
		return 0;
	return static_cast<uint64_t>(now.tv_sec) * 1'000'000'000 + static_cast<uint64_t>(now.tv_nsec);
}
#endif

template <typename Call>
inline auto Measure([[maybe_unused]] const char* operation, Call&& call)
{
#ifdef __ANDROID__
	if (Enabled())
	{
		const uint64_t begin_ns = MonotonicNanoseconds();
		const auto result = call();
		const uint64_t end_ns = MonotonicNanoseconds();
		constexpr uint64_t kMinimumWaitNs = 1'000'000;
		if (begin_ns != 0 && end_ns >= begin_ns && (end_ns - begin_ns >= kMinimumWaitNs || result != 0))
		{
			__android_log_print(ANDROID_LOG_INFO, "GT4VulkanTiming",
				"vk_wait op=%s begin_ns=%" PRIu64 " end_ns=%" PRIu64 " result=%d",
				operation, begin_ns, end_ns, static_cast<int>(result));
		}
		return result;
	}
#endif
	return call();
}

template <typename Call>
inline void MeasureFifoPhase([[maybe_unused]] const char* phase, [[maybe_unused]] uint32_t qwords, Call&& call)
{
#ifdef __ANDROID__
	if (Enabled())
	{
		const uint64_t begin_ns = MonotonicNanoseconds();
		call();
		const uint64_t end_ns = MonotonicNanoseconds();
		if (begin_ns != 0 && end_ns >= begin_ns)
		{
			__android_log_print(ANDROID_LOG_INFO, "GT4VulkanTiming",
				"gs_fifo_phase phase=%s qwords=%u begin_ns=%" PRIu64 " end_ns=%" PRIu64,
				phase, qwords, begin_ns, end_ns);
		}
		return;
	}
#endif
	call();
}
} // namespace GSVulkanWaitTiming
