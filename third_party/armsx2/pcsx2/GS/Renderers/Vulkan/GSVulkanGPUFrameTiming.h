// SPDX-License-Identifier: GPL-3.0+

#pragma once

#include <cstdint>

#ifdef __ANDROID__
#include <cstdlib>
#endif

namespace GSVulkanGPUFrameTiming
{
#ifdef __ANDROID__
inline constexpr char kLogTag[] = "GT4VulkanGPUFrame";

inline bool Requested()
{
	const char* value = std::getenv("GT4_VULKAN_GPU_FRAME_TIMING");
	return value && value[0] == '1' && value[1] == '\0';
}
inline bool PassTimingRequested()
{
	const char* value = std::getenv("GT4_VULKAN_GPU_PASS_TIMING");
	return value && value[0] == '1' && value[1] == '\0';
}
#endif

// Only the low timestampValidBits bits are meaningful. Unsigned subtraction also handles a full-width wrap.
constexpr std::uint64_t TickDelta(std::uint64_t begin, std::uint64_t end, unsigned valid_bits)
{
	if (valid_bits == 0)
		return 0;
	const std::uint64_t elapsed = end - begin;
	return valid_bits >= 64 ? elapsed : elapsed & ((std::uint64_t{1} << valid_bits) - 1);
}
} // namespace GSVulkanGPUFrameTiming
