// SPDX-FileCopyrightText: 2002-2026 PCSX2 Dev Team
// SPDX-License-Identifier: GPL-3.0+

#include "GS.h"
#include "GS/GSLzma.h"
#include "GSDumpReplayer.h"

#include "GT4GSStreamHook.h"
#include "GameList.h"
#include "Gif.h"
#include "Gif_Unit.h"
#include "Host.h"
#include "ImGui/ImGuiManager.h"
#include "ImGui/ImGuiOverlays.h"
#include "R3000A.h"
#include "R5900.h"
#include "VMManager.h"
#include "VUmicro.h"

#include "imgui.h"

#include "fmt/format.h"

#include "common/Error.h"
#include "common/FileSystem.h"
#include "common/Path.h"
#include "common/StringUtil.h"
#include "common/Threading.h"
#include "common/Timer.h"

#include <atomic>
#ifdef __ANDROID__
#include "GS/Renderers/HW/GSTextureCache.h"
#include <android/log.h>
#include <fstream>
#include <unordered_map>

void GSBeginFlarePacketTrace(u32 generation, u32 pixel, u32 qwords);

namespace {
struct FlareReplayTag
{
	char kind = 0;
	u32 generation = 0;
	u32 pixel = 0;
	u32 bytes = 0;
	u64 hash = 0;
};

struct FlareCpuRow
{
	u32 generation = 0;
	std::array<u8, 512> red{};
};
std::array<FlareCpuRow, 8> s_flare_cpu_rows;

bool UseFlareCpuAlphaReference()
{
	static const bool enabled = std::getenv("GT4_FLARE_REPLAY_CPU_ALPHA") != nullptr;
	return enabled;
}

bool ApplyFlareCpuAlpha(const FlareReplayTag& tag, const u8* data, std::vector<u8>& output)
{
	const FlareCpuRow& row = s_flare_cpu_rows[tag.generation % s_flare_cpu_rows.size()];
	if (row.generation != tag.generation || tag.pixel >= row.red.size() || tag.bytes < 16)
		return false;
	static const bool force_zero = std::getenv("GT4_FLARE_REPLAY_CPU_ZERO") != nullptr;
	const u32 red = force_zero ? 0 : row.red[tag.pixel];
	u64 gif_tag[2];
	std::memcpy(gif_tag, data, sizeof(gif_tag));
	const u32 loops = static_cast<u32>(gif_tag[0]) & 0x7fffu;
	const bool packed_xyzf = (gif_tag[0] >> 58) == (3ull << 2) &&
		(gif_tag[1] & 0xfffull) == 0x412u && tag.bytes == 16u + loops * 48u;
	if (!packed_xyzf)
		return false;
	if (red == 0)
	{
		// Model the short zero-visibility kick as an empty GIF packet with EOP set.
		// The separate setup kick in the capture is replayed unmodified.
		constexpr u64 empty_eop[2] = {1ull << 15, 0};
		output.resize(sizeof(empty_eop));
		std::memcpy(output.data(), empty_eop, sizeof(empty_eop));
		return true;
	}
	output.assign(data, data + tag.bytes);
	// PACKED RGBAQ lies between ST and XYZF. Its alpha is the low byte of word 3.
	for (u32 vertex = 0; vertex < loops; ++vertex)
	{
		u8& alpha = output[16u + vertex * 48u + 16u + 12u];
		alpha = static_cast<u8>((static_cast<u32>(alpha) * red) / 255u);
	}
	return true;
}

const FlareReplayTag* FindFlareReplayTag(u32 packet)
{
	static const auto tags = [] {
		std::unordered_map<u32, FlareReplayTag> result;
		const char* path = std::getenv("GT4_FLARE_REPLAY_TAGS");
		if (!path)
			return result;
		std::ifstream input(path);
		u32 index;
		FlareReplayTag tag;
		bool invalid = false;
		while (input >> index >> tag.kind >> tag.generation >> tag.pixel >> tag.bytes >> std::hex >> tag.hash >> std::dec)
		{
			if (!tag.generation || tag.pixel >= 512 || (tag.kind != 'G' && tag.kind != 'R') ||
				!result.emplace(index, tag).second)
			{
				invalid = true;
				break;
			}
		}
		if (invalid || !input.eof() || result.empty())
		{
			Console.Error("GS flare replay tags could not be loaded");
			result.clear();
		}
		__android_log_print(ANDROID_LOG_INFO, "GT4VulkanTiming",
			"gs_flare_replay_tags count=%u", static_cast<unsigned>(result.size()));
		return result;
	}();
	const auto it = tags.find(packet);
	return it == tags.end() ? nullptr : &it->second;
}
}
#endif

static void GSDumpReplayerCpuReserve();
static void GSDumpReplayerCpuShutdown();
static void GSDumpReplayerCpuReset();
static void GSDumpReplayerCpuStep();
static void GSDumpReplayerCpuExecute();
static void GSDumpReplayerExitExecution();
static void GSDumpReplayerCancelInstruction();
static void GSDumpReplayerCpuClear(u32 addr, u32 size);

static std::unique_ptr<GSDumpFile> s_dump_file;
static u32 s_current_packet = 0;
static u32 s_dump_frame_number = 0;
static s32 s_dump_loop_count = 0;
static bool s_dump_running = false;
static bool s_needs_state_loaded = false;
static u64 s_frame_ticks = 0;
static u64 s_next_frame_time = 0;
static bool s_is_dump_runner = false;
static GSDumpReplayer::PacketHook s_packet_hook = nullptr;
static GSDumpReplayer::ReadFifoHook s_read_fifo_hook = nullptr;
static GSDumpReplayer::InitialStateHook s_initial_state_hook = nullptr;

R5900cpu GSDumpReplayerCpu = {
	GSDumpReplayerCpuReserve,
	GSDumpReplayerCpuShutdown,
	GSDumpReplayerCpuReset,
	GSDumpReplayerCpuStep,
	GSDumpReplayerCpuExecute,
	GSDumpReplayerExitExecution,
	GSDumpReplayerCancelInstruction,
	GSDumpReplayerCpuClear};

static InterpVU0 gsDumpVU0;
static InterpVU1 gsDumpVU1;

bool GSDumpReplayer::IsReplayingDump()
{
	// GT4Recomp private Android build: a GS stream (libgt4gs) boots and runs like a dump -- no BIOS, no disc.
	return static_cast<bool>(s_dump_file) || gt4gs::IsActive();
}

bool GSDumpReplayer::IsRunner()
{
	return s_is_dump_runner;
}

void GSDumpReplayer::SetIsDumpRunner(bool is_runner)
{
	s_is_dump_runner = is_runner;
}

void GSDumpReplayer::SetLoopCount(s32 loop_count)
{
	s_dump_loop_count = loop_count - 1;
}

int GSDumpReplayer::GetLoopCount()
{
	return s_dump_loop_count;
}

bool GSDumpReplayer::Initialize(const char* filename, Error* error)
{
	Common::Timer timer;
	Console.WriteLn("(GSDumpReplayer) Reading file '%s'...", filename);

	Error dump_error;
	s_dump_file = GSDumpFile::OpenGSDump(filename, &dump_error);
	if (!s_dump_file || !s_dump_file->ReadFile(&dump_error))
	{
		Error::SetStringFmt(error, TRANSLATE_FS("GSDumpReplayer", "Failed to open or read '{}': {}"),
			Path::GetFileName(filename), dump_error.GetDescription());
		s_dump_file.reset();
		return false;
	}

	Console.WriteLn("(GSDumpReplayer) Read file in %.2f ms.", timer.GetTimeMilliseconds());

	// Worth a line of its own: a dump captured before the capture path read the texture
	// cache back holds stale local memory wherever the hardware renderer drew, and every
	// renderer that honours that memory will render the residue without complaining.
	// Nothing else in the file distinguishes the two, so say which this one is.
	Console.WriteLn("(GSDumpReplayer) Local memory: %s.",
		!s_dump_file->HasProvenance() ?
			"the dump does not say whether render targets were read back before the snapshot" :
			(s_dump_file->TargetsWereReadBack() ? "render targets were read back before the snapshot" :
												  "render targets were NOT read back before the snapshot"));

	// We replace all CPUs.
	Cpu = &GSDumpReplayerCpu;
	psxCpu = &psxInt;
	CpuVU0 = &gsDumpVU0;
	CpuVU1 = &gsDumpVU1;

	// loop infinitely by default
	s_dump_loop_count = -1;

	return true;
}

bool GSDumpReplayer::ChangeDump(const char* filename)
{
	Console.WriteLn("(GSDumpReplayer) Switching to '%s'...", filename);

	if (!VMManager::IsGSDumpFileName(filename))
	{
		Host::ReportFormattedErrorAsync("GSDumpReplayer", "'%s' is not a GS dump.", filename);
		return false;
	}

	Error error;
	std::unique_ptr<GSDumpFile> new_dump(GSDumpFile::OpenGSDump(filename));
	if (!new_dump || !new_dump->ReadFile(&error))
	{
		Host::ReportErrorAsync("GSDumpReplayer", fmt::format("Failed to open or read '{}': {}",
													 Path::GetFileName(filename), error.GetDescription()));
		return false;
	}

	s_dump_file = std::move(new_dump);
	s_current_packet = 0;

	// Don't forget to reset the GS!
	GSDumpReplayerCpuReset();
	return true;
}

void GSDumpReplayer::Shutdown()
{
	if (!s_dump_file && gt4gs::IsActive())
	{
		gt4gs::Shutdown();
		return;
	}

	Console.WriteLn("(GSDumpReplayer) Shutting down.");

	Cpu = nullptr;
	psxCpu = nullptr;
	CpuVU0 = nullptr;
	CpuVU1 = nullptr;
	s_dump_file.reset();
}

std::string GSDumpReplayer::GetDumpSerial()
{
	std::string ret;

	if (!s_dump_file && gt4gs::IsActive())
		return gt4gs::GetSerial();

	if (!s_dump_file->GetSerial().empty())
	{
		ret = s_dump_file->GetSerial();
	}
	else if (s_dump_file->GetCRC() != 0)
	{
		// old dump files don't have serials, but we have the crc...
		// so, let's try searching the game list for a crc match.
		auto lock = GameList::GetLock();
		const GameList::Entry* entry = GameList::GetEntryByCRC(s_dump_file->GetCRC());
		if (entry)
			ret = entry->serial;
	}

	return ret;
}

u32 GSDumpReplayer::GetDumpCRC()
{
	// GT4Recomp private Android build: a GS stream has no dump file to ask (the fork frontend reports CRC 0).
	if (!s_dump_file && gt4gs::IsActive())
		return 0;

	return s_dump_file->GetCRC();
}

u32 GSDumpReplayer::GetFrameNumber()
{
	return s_dump_frame_number;
}

u32 GSDumpReplayer::GetDumpFrameCount()
{
	// Counted from the packet list rather than tracked as the replay runs: a caller
	// wants this before the first loop has finished, and the packets are already in
	// memory. Dumps are tens of thousands of packets, so the walk is trivial and is
	// not worth caching.
	if (!s_dump_file)
		return 0;

	u32 frames = 0;
	for (const GSDumpFile::GSData& packet : s_dump_file->GetPackets())
		frames += (packet.id == GSDumpTypes::GSType::VSync) ? 1 : 0;
	return frames;
}

void GSDumpReplayer::SetPacketHook(PacketHook hook)
{
	s_packet_hook = hook;
}

void GSDumpReplayer::SetReadFifoHook(ReadFifoHook hook)
{
	s_read_fifo_hook = hook;
}

void GSDumpReplayer::SetInitialStateHook(InitialStateHook hook)
{
	s_initial_state_hook = hook;
}

void GSDumpReplayerCpuReserve()
{
}

void GSDumpReplayerCpuShutdown()
{
}

void GSDumpReplayerCpuReset()
{
	s_needs_state_loaded = true;
	s_current_packet = 0;
	s_dump_frame_number = 0;
}

static void GSDumpReplayerLoadInitialState()
{
	// reset GS registers to initial dump values
	std::memcpy(PS2MEM_GS, s_dump_file->GetRegsData().data(),
		std::min(Ps2MemSize::GSregs, static_cast<u32>(s_dump_file->GetRegsData().size())));

	// load GS state
	freezeData fd = {static_cast<int>(s_dump_file->GetStateData().size()),
		const_cast<u8*>(s_dump_file->GetStateData().data())};
	MTGS::FreezeData mfd = {&fd, 0};
	MTGS::Freeze(FreezeAction::Load, mfd);
	if (mfd.retval != 0)
		Host::ReportFormattedErrorAsync("GSDumpReplayer", "Failed to load GS state.");
}

static void GSDumpReplayerSendPacketToMTGS(GIF_PATH path, const u8* data, size_t length)
{
	pxAssert((length % 16) == 0 && length < UINT32_MAX);

	const u32 truncated_length = static_cast<u32>(length);

	Gif_Path& gifPath = gifUnit.gifPath[path];
	gifPath.CopyGSPacketData(const_cast<u8*>(data), truncated_length);

	GS_Packet gsPack;
	gsPack.offset = gifPath.curOffset;
	gsPack.size = truncated_length;
	gifPath.curOffset += length;
	Gif_AddCompletedGSPacket(gsPack, path);
}

static void GSDumpReplayerUpdateFrameLimit()
{
	constexpr u32 default_frame_limit = 60;
	const u32 frame_limit = static_cast<u32>(default_frame_limit * VMManager::GetTargetSpeed());

	if (frame_limit > 0)
		s_frame_ticks = (GetTickFrequency() + (frame_limit / 2)) / frame_limit;
	else
		s_frame_ticks = 0;
}

static void GSDumpReplayerFrameLimit()
{
	if (s_frame_ticks == 0)
		return;

	// Frame limiter
	u64 now = GetCPUTicks();
	const s64 ms = GetTickFrequency() / 1000;
	const s64 sleep = s_next_frame_time - now - ms;
	if (sleep > ms)
		Threading::Sleep(static_cast<s32>(sleep / ms));
	while ((now = GetCPUTicks()) < s_next_frame_time)
		ShortSpin();
	s_next_frame_time = std::max(now, s_next_frame_time + s_frame_ticks);
}

void GSDumpReplayerCpuStep()
{
	if (s_needs_state_loaded)
	{
		GSDumpReplayerLoadInitialState();
		s_needs_state_loaded = false;
		if (s_initial_state_hook)
			s_initial_state_hook();
	}

	const u32 this_packet = s_current_packet;
	const GSDumpFile::GSData& packet = s_dump_file->GetPackets()[s_current_packet];
	s_current_packet = (s_current_packet + 1) % static_cast<u32>(s_dump_file->GetPackets().size());
	if (s_current_packet == 0)
	{
		s_dump_frame_number = 0;
		if (s_dump_loop_count > 0)
			s_dump_loop_count--;
		else if (s_dump_loop_count == 0)
		{
			Host::RequestVMShutdown(false, false, false);
			s_dump_running = false;
		}
	}

#ifdef __ANDROID__
	const FlareReplayTag* flare = FindFlareReplayTag(this_packet);
	if (flare && ((flare->kind == 'G' && packet.id != GSDumpTypes::GSType::Transfer) ||
		(flare->kind == 'R' && packet.id != GSDumpTypes::GSType::ReadFIFO2)))
	{
		__android_log_print(ANDROID_LOG_ERROR, "GT4VulkanTiming", "gs_flare_replay_tag_error packet=%u", this_packet);
		flare = nullptr;
	}
#endif
	switch (packet.id)
	{
		case GSDumpTypes::GSType::Transfer:
		{
			switch (packet.path)
			{
				case GSDumpTypes::GSTransferPath::Path1Old:
				{
					if(packet.length > 16384)
					{
						Console.Error("GSDumpReplayer: Path1Old transfer exceeds 16KB buffer. Skipping transfer");
						break;
					}
					// The dump stores exactly packet.length bytes for this packet, so
					// the transfer is packet.data[0, length). This used to read from
					// packet.data + (16384 - length): that offset is the VU1 address the
					// bytes came FROM on the console, not an offset into the packet, so
					// the read walked into the following packets' bytes and, for a short
					// packet at the end of a dump, past the end of the buffer entirely.
					// The staging copy that offset needed went with it -- the send path
					// copies into the GIF path's own ring anyway.
					GSDumpReplayerSendPacketToMTGS(GIF_PATH_1, packet.data, packet.length);
				}
				break;

				case GSDumpTypes::GSTransferPath::Path1New:
				case GSDumpTypes::GSTransferPath::Path2:
				case GSDumpTypes::GSTransferPath::Path3:
				{
#ifdef __ANDROID__
					if (flare)
					{
						u64 hash = 0xCBF29CE484222325ull;
						for (u32 i = 0; i < static_cast<u32>(packet.length); ++i)
							hash = (hash ^ packet.data[i]) * 0x100000001B3ull;
						if (flare->bytes != static_cast<u32>(packet.length) || flare->hash != hash ||
							packet.path != GSDumpTypes::GSTransferPath::Path1New)
						{
							__android_log_print(ANDROID_LOG_ERROR, "GT4VulkanTiming", "gs_flare_replay_tag_error packet=%u", this_packet);
							flare = nullptr;
						}
						else if (UseFlareCpuAlphaReference())
						{
							std::vector<u8> adjusted;
							if (ApplyFlareCpuAlpha(*flare, packet.data, adjusted))
							{
								GSDumpReplayerSendPacketToMTGS(GIF_PATH_1, adjusted.data(), adjusted.size());
								__android_log_print(ANDROID_LOG_INFO, "GT4VulkanTiming",
									"gs_flare_cpu_reference packet=%u generation=%u pixel=%u",
									this_packet, flare->generation, flare->pixel);
								break;
							}
							__android_log_print(ANDROID_LOG_ERROR, "GT4VulkanTiming",
								"gs_flare_cpu_reference_error packet=%u", this_packet);
							flare = nullptr;
						}
						else
						{
							const auto tag = *flare;
							MTGS::RunOnGSThread([tag]() { GSBeginFlarePacketTrace(tag.generation, tag.pixel, tag.bytes / 16); });
						}
					}
#endif
					GSDumpReplayerSendPacketToMTGS(static_cast<GIF_PATH>(static_cast<u8>(packet.path) - 1),
						packet.data, packet.length);
#ifdef __ANDROID__
					if (flare)
						MTGS::RunOnGSThread([]() { GSBeginFlarePacketTrace(0, 0, 0); });
#endif
				}
				break;

				default:
					break;
			}
			break;
		}

		case GSDumpTypes::GSType::VSync:
		{
			s_dump_frame_number++;
			GSDumpReplayerUpdateFrameLimit();
			GSDumpReplayerFrameLimit();
			MTGS::PostVsyncStart(false);
			VMManager::Internal::VSyncOnCPUThread();
			if (VMManager::Internal::IsExecutionInterrupted())
				GSDumpReplayerExitExecution();
			Host::PumpMessagesOnCPUThread();
		}
		break;

		case GSDumpTypes::GSType::ReadFIFO2:
		{
			u32 size;
			std::memcpy(&size, packet.data, sizeof(size));

			// Allocate an extra quadword, some transfers write too much (e.g. Lego Racers 2 with Z24 downloads).
			std::unique_ptr<u8[]> arr(new u8[(size + 1) * 16]);
#ifdef __ANDROID__
			if (flare && (size != 128 || flare->bytes != size * 16))
			{
				__android_log_print(ANDROID_LOG_ERROR, "GT4VulkanTiming", "gs_flare_replay_tag_error packet=%u", this_packet);
				flare = nullptr;
			}
			if (flare)
			{
				const u32 generation = flare->generation;
				static const bool gpu_only = std::getenv("GT4_FLARE_GPU_ONLY") != nullptr;
				if (UseFlareCpuAlphaReference())
				{
					MTGS::InitAndReadFIFO(arr.get(), size);
					FlareCpuRow& row = s_flare_cpu_rows[generation % s_flare_cpu_rows.size()];
					row.generation = generation;
					for (size_t pixel = 0; pixel < row.red.size(); ++pixel)
						row.red[pixel] = arr[pixel * 4];
				}
				else if (gpu_only)
				{
					MTGS::RunOnGSThread([generation]() {
						std::array<u8, 129 * 16> ignored{};
						GSTextureCache::BeginFlareRead(generation, true);
						GSInitAndReadFIFO(ignored.data(), 128);
						GSTextureCache::EndGpuOnlyFlareRead(ignored.data());
					});
				}
				else
				{
					MTGS::RunOnGSThread([generation]() { GSTextureCache::BeginFlareRead(generation); });
					MTGS::InitAndReadFIFO(arr.get(), size);
					MTGS::RunOnGSThread([]() { GSTextureCache::BeginFlareRead(0); });
				}
				break;
			}
#endif
			MTGS::InitAndReadFIFO(arr.get(), size);
			if (s_read_fifo_hook)
				s_read_fifo_hook(this_packet, arr.get(), size);
		}
		break;

		case GSDumpTypes::GSType::Registers:
		{
			std::memcpy(PS2MEM_GS, packet.data, std::min<s32>(static_cast<u32>(packet.length), Ps2MemSize::GSregs));
		}
		break;
	}

	if (s_packet_hook)
		s_packet_hook(this_packet, packet.id == GSDumpTypes::GSType::VSync);
}

void GSDumpReplayerCpuExecute()
{
	s_dump_running = true;
	s_next_frame_time = GetCPUTicks();

	while (s_dump_running)
	{
		GSDumpReplayerCpuStep();
	}
}

void GSDumpReplayerExitExecution()
{
	s_dump_running = false;
}

void GSDumpReplayerCancelInstruction()
{
}

void GSDumpReplayerCpuClear(u32 addr, u32 size)
{
}

void GSDumpReplayer::RenderUI()
{
	// GT4Recomp private Android build: a GS stream has no dump file, so there is no frame/packet line to draw. Drawing
	// them read the null dump on the first VSync and aborted the GS thread (owner's S23, 2026-11-06). The game's own HUD
	// is the only overlay here.
	if (!s_dump_file)
		return;

	const float scale = ImGuiManager::GetGlobalScale();
	const float shadow_offset = std::ceil(1.0f * scale);
	const float margin = std::ceil(GSConfig.OsdMargin * scale);
	const float spacing = std::ceil(5.0f * scale);
	float position_y = margin;

	ImDrawList* dl = ImGui::GetBackgroundDrawList();
	ImFont* const font = ImGuiManager::GetFixedFont();
	const float font_size = ImGuiManager::GetFontSizeStandard();

	std::string text;
	ImVec2 text_size;
	text.reserve(128);

#define DRAW_LINE(font, size, text, color) \
	do \
	{ \
		text_size = font->CalcTextSizeA(size, std::numeric_limits<float>::max(), -1.0f, (text), nullptr, nullptr); \
		const ImVec2 text_pos = CalculatePerformanceOverlayTextPosition(GSConfig.OsdMessagesPos, margin, text_size, ImGuiManager::GetWindowWidth(), position_y); \
		dl->AddText(font, size, ImVec2(text_pos.x + shadow_offset, text_pos.y + shadow_offset), IM_COL32(0, 0, 0, 100), (text)); \
		dl->AddText(font, size, text_pos, color, (text)); \
		position_y += text_size.y + spacing; \
	} while (0)

	fmt::format_to(std::back_inserter(text), "Dump Frame: {}", s_dump_frame_number);
	DRAW_LINE(font, font_size, text.c_str(), IM_COL32(255, 255, 255, 255));

	text.clear();
	fmt::format_to(std::back_inserter(text), "Packet Number: {}/{}", s_current_packet, static_cast<u32>(s_dump_file->GetPackets().size()));
	DRAW_LINE(font, font_size, text.c_str(), IM_COL32(255, 255, 255, 255));

#undef DRAW_LINE
}
