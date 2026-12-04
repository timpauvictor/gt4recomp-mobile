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
inline bool DisplayTimingRequested()
{
	const char* value = std::getenv("GT4_VULKAN_DISPLAY_TIMING");
	return value && value[0] == '1' && value[1] == '\0';
}
inline bool PassTimingRequested()
{
	const char* value = std::getenv("GT4_VULKAN_GPU_PASS_TIMING");
	return value && value[0] == '1' && value[1] == '\0';
}

inline bool SceneTimingRequested()
{
	const char* value = std::getenv("GT4_VULKAN_GPU_SCENE_TIMING");
	return value && value[0] == '1' && value[1] == '\0';
}
inline bool PassTrafficRequested()
{
	const char* value = std::getenv("GT4_VULKAN_GPU_PASS_TRAFFIC");
	return value && value[0] == '1' && value[1] == '\0';
}

inline bool RenderPassTimingRequested()
{
	const char* value = std::getenv("GT4_VULKAN_GPU_RENDERPASS_TIMING");
	return value && value[0] == '1' && value[1] == '\0';
}
#endif

// Mix the operation ordinal so successive frames do not sample fixed draw positions.
inline constexpr unsigned kSceneSamplePeriod = 128;
inline constexpr unsigned kRenderPassSamplePeriod = 8;

constexpr bool SampleSceneOperation(std::uint64_t ordinal, unsigned period = kSceneSamplePeriod)
{
	ordinal = (ordinal ^ (ordinal >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
	ordinal = (ordinal ^ (ordinal >> 27)) * UINT64_C(0x94d049bb133111eb);
	return ((ordinal ^ (ordinal >> 31)) & (period - 1)) == 0;
}

// Only the low timestampValidBits bits are meaningful. Unsigned subtraction also handles a full-width wrap.
constexpr std::uint64_t TickDelta(std::uint64_t begin, std::uint64_t end, unsigned valid_bits)
{
	if (valid_bits == 0)
		return 0;
	const std::uint64_t elapsed = end - begin;
	return valid_bits >= 64 ? elapsed : elapsed & ((std::uint64_t{1} << valid_bits) - 1);
}
// Convert an already completed timestamp by going backwards from a paired
// DEVICE / CLOCK_MONOTONIC sample. A zero result means calibration is unavailable.
constexpr std::uint64_t GpuEndMonotonicNs(std::uint64_t gpu_end, std::uint64_t gpu_reference,
	std::uint64_t cpu_reference, std::uint64_t cpu_submit, std::uint64_t max_deviation,
	unsigned valid_bits, double period_ns)
{
	constexpr std::uint64_t MAX_DEVIATION_NS = 100'000;
	constexpr std::uint64_t MAX_SAMPLE_AGE_NS = 250'000'000;
	if (valid_bits == 0 || valid_bits > 64 || !(period_ns > 0.0) ||
		max_deviation > MAX_DEVIATION_NS || cpu_submit == 0 || cpu_reference < cpu_submit ||
		cpu_reference - cpu_submit > MAX_SAMPLE_AGE_NS)
		return 0;
	const std::uint64_t half_range = std::uint64_t{1} << (valid_bits - 1);
	// A whole device wrap must be impossible within the observed CPU window.
	if (half_range * period_ns <= static_cast<double>(cpu_reference - cpu_submit + max_deviation))
		return 0;
	const std::uint64_t age_ticks = TickDelta(gpu_end, gpu_reference, valid_bits);
	const double age_ns = age_ticks * period_ns;
	if (age_ticks >= half_range || !(age_ns <= static_cast<double>(cpu_reference - cpu_submit + max_deviation)) ||
		age_ns >= static_cast<double>(cpu_reference))
		return 0;
	return cpu_reference - static_cast<std::uint64_t>(age_ns);
}
} // namespace GSVulkanGPUFrameTiming
