// SPDX-License-Identifier: GPL-3.0+
//
// GT4Recomp private Android test build (PCSX2-tainted, GPL). NOT distributed and never published.
//
// libgt4gs.so: the ARMSX2 (PCSX2-family) GS running inside the GT4Recomp Android game process. This file is the host
// around it: the frontend stubs PCSX2 expects (a port of the owner's fork frontend, gt4recomp-gs pcsx2-gt4gs), the
// Android window (SDL's ANativeWindow, given by the game), the GS settings, the boot of the GS-only VM and the C ABI
// declared in gt4gs_api.h.

#include "gt4gs_host.h"
#include "gt4gs_hud.h"

#include "common/Assertions.h"
#include "common/Console.h"
#include "common/Error.h"
#include "common/FileSystem.h"
#include "common/MemorySettingsInterface.h"
#include "common/Path.h"
#include "common/ProgressCallback.h"
#include "common/SHA256.h"
#include "common/StringUtil.h"
#include "common/Timer.h"

#include "pcsx2/PrecompiledHeader.h"

#include "pcsx2/Config.h"
#include "pcsx2/GS.h"
#include "pcsx2/GS/GS.h"
#include "pcsx2/GS/GSUtil.h"

#if defined(__ANDROID__)
#include <EGL/egl.h>
#include <GLES2/gl2.h>
#endif
#include "pcsx2/GS/Renderers/Common/GSDevice.h"
#if defined(ARMSX2_USE_ADRENOTOOLS)
#include "pcsx2/GS/Renderers/Vulkan/VKLoader.h"
#include <dlfcn.h>
#endif
#include "pcsx2/GSDumpReplayer.h"
#include "pcsx2/Host.h"
#include "pcsx2/PerformanceMetrics.h"
#include "pcsx2/Achievements.h"
#include "pcsx2/ImGui/FullscreenUI.h"
#include "pcsx2/ImGui/ImGuiFullscreen.h"
#include "pcsx2/ImGui/ImGuiManager.h"
#include "pcsx2/INISettingsInterface.h"
#include "pcsx2/Memory.h"
#include "pcsx2/MTGS.h"
#include "pcsx2/PerformanceMetrics.h"
#include "pcsx2/Achievements.h"
#include "pcsx2/ImGui/FullscreenUI.h"
#include "pcsx2/ImGui/ImGuiFullscreen.h"
#include "pcsx2/ImGui/ImGuiManager.h"
#include "pcsx2/SIO/Pad/Pad.h"
#include "pcsx2/VMManager.h"

#include "gt4gs_api.h"
#include "gt4gs_queue.h"
#include "gt4gs_replayer.h"

#include <android/log.h>
#include <dirent.h>
#include <sched.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <android/native_window.h>

#include <atomic>
#include <chrono>
#include <cinttypes>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

using namespace gt4gs;

namespace {

constexpr const char *kLogTag = "GT4Recomp-gs";
constexpr const char *kVersion = "gt4gs 0.1 (ARMSX2 1049db37fb, in-process private test build)";
constexpr u32 kBootTimeoutSeconds = 60;
// PCSX2 tracks the display rectangle (0,0,1,2 crops the one column and two rows GT4's display leaves outside the
// picture), as the Windows gt4-gs build does.
constexpr int kDisplayCrop[4] = {0, 0, 1, 2};

MemorySettingsInterface s_settings;

std::unique_ptr<QueueSource> s_source;
std::string s_serial = "SCUS-97328";
std::string s_error_text;
std::string s_data_root;
std::string s_config_path;
std::string s_overrides_path;
std::string s_renderer_name = "OpenGL";
bool s_log_performance = false;
std::string s_parity_dump_path;
u32 s_parity_expected_frames = 0;
u32 s_parity_frame = 0;
u32 s_parity_hashes = 0;

std::thread s_cpu_thread;
std::mutex s_boot_mutex;
std::condition_variable s_boot_cv;
bool s_boot_finished = false;
bool s_boot_ok = false;
std::string s_boot_error;
std::atomic<bool> s_booted{false};
std::atomic<bool> s_started{false};
std::atomic<bool> s_boot_deferred{false};
std::atomic<bool> s_finished{false};
std::atomic<bool> s_stopping{false};
int s_preferred_backend = -1;

// --- the window (ANativeWindow from SDL) -------------------------------------------------------------
std::mutex s_window_mutex;
std::condition_variable s_window_cv;
ANativeWindow *s_window = nullptr;         // the game's surface, borrowed with a reference
ANativeWindow *s_acquired_window = nullptr;  // the GS thread's own reference for the live swap chain
u32 s_window_width = 0;
u32 s_window_height = 0;
float s_window_refresh_rate = 0.0f;

// --- tasks queued for the CPU thread (Host::RunOnCPUThread) ------------------------------------------
struct HostTask {
  void (*function)(void *);
  void *argument;
};
std::mutex s_tasks_mutex;
std::vector<HostTask> s_tasks;

void LogLine(const char *format, ...) {
  std::va_list args;
  va_start(args, format);
  std::fprintf(stderr, "[gt4gs] ");
  std::vfprintf(stderr, format, args);
  std::fprintf(stderr, "\n");
  std::fflush(stderr);
  va_end(args);
}

void LogQueueTiming(const QueueSource::TimingWindow &timing) {
  const auto tuple = [](const QueueSource::DurationSamples &samples) {
    return std::to_string(samples.count) + "," + std::to_string(samples.total_ns) + "," +
           std::to_string(samples.max_ns);
  };
  LogLine("queue timing vsync=%" PRIu64 "-%" PRIu64 " peak_bytes=%zu "
          "samples=count,total_ns,max_ns gif_build=%s gif_enqueue=%s capacity_wait=%s vsync_wait=%s "
          "readback_wait=%s async_readback_reply=%s consumer_idle=%s",
          timing.first_vsync, timing.last_vsync, timing.peak_queued_bytes,
          tuple(timing.gif_build).c_str(), tuple(timing.gif_enqueue).c_str(), tuple(timing.capacity_wait).c_str(),
          tuple(timing.vsync_wait).c_str(), tuple(timing.readback_wait).c_str(),
          tuple(timing.async_readback_reply).c_str(), tuple(timing.consumer_idle).c_str());
}

// Copies every key of the sections PCSX2's GS reads from `path` into the in-memory settings layer. The Windows
// launcher writes exactly these sections, and the owner's own file is applied on top of them, so a line he adds wins.
bool ApplyIniFile(const char *path, bool report_missing) {
  if (path == nullptr || *path == '\0') return true;
  if (!FileSystem::FileExists(path)) {
    if (report_missing) LogLine("settings file %s not found; defaults kept", path);
    return false;
  }
  INISettingsInterface ini{std::string(path)};
  if (!ini.Load()) {
    LogLine("settings file %s could not be read", path);
    return false;
  }
  u32 applied = 0;
  for (const char *section : {"EmuCore/GS", "EmuCore", "Folders", "GT4GS"}) {
    for (const auto &[key, value] : ini.GetKeyValueList(section)) {
      s_settings.SetStringValue(section, key.c_str(), value.c_str());
      ++applied;
    }
  }
  LogLine("settings: %u values from %s", applied, path);
  return true;
}

// The textures folder and the replacement pack under it, in game.log. The ARMSX2 GS reads PCSX2's layout
// (`<textures>/<serial>/replacements`, GSTextureReplacements::GetGameTextureDirectory), so this line is the proof that
// the pack the player picked on the phone (copied once into the app's folders by the launcher) arrived; the count is
// every file under the replacements folder, recursively.
void LogTextureReplacements() {
  const bool loading = s_settings.GetBoolValue("EmuCore/GS", "LoadTextureReplacements", false);
  const std::string game_folder = Path::Combine(EmuFolders::Textures, s_serial);
  const std::string replacements = Path::Combine(game_folder, "replacements");
  FileSystem::FindResultsArray files;
  const bool found = FileSystem::FindFiles(
      replacements.c_str(), "*", FILESYSTEM_FIND_FILES | FILESYSTEM_FIND_HIDDEN_FILES | FILESYSTEM_FIND_RECURSIVE, &files);
  if (found) {
    LogLine("textures: folder %s, loading %s, %zu replacement files under %s", EmuFolders::Textures.c_str(),
            loading ? "on" : "off", files.size(), replacements.c_str());
  } else {
    LogLine("textures: folder %s, loading %s, no replacements folder under %s", EmuFolders::Textures.c_str(),
            loading ? "on" : "off", replacements.c_str());
  }
}

#if defined(__ANDROID__)
// TASK-186 round 7: the GL identity ARMSX2's Auto rule is decided from. A 1x1 pbuffer and a GLES2 context, destroyed
// before the GS creates its own context on the game's window. Returns false when no context can be made, in which case
// the caller keeps the library's default.
static bool QueryGlIdentity(std::string *vendor, std::string *renderer, std::string *version) {
  EGLDisplay display = eglGetDisplay(EGL_DEFAULT_DISPLAY);
  if (display == EGL_NO_DISPLAY || eglInitialize(display, nullptr, nullptr) != EGL_TRUE) return false;
  const EGLint config_attribs[] = {EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
                                   EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_NONE};
  EGLConfig config = nullptr;
  EGLint config_count = 0;
  if (eglChooseConfig(display, config_attribs, &config, 1, &config_count) != EGL_TRUE || config_count == 0) {
    eglTerminate(display);
    return false;
  }
  const EGLint surface_attribs[] = {EGL_WIDTH, 1, EGL_HEIGHT, 1, EGL_NONE};
  EGLSurface surface = eglCreatePbufferSurface(display, config, surface_attribs);
  const EGLint context_attribs[] = {EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE};
  EGLContext context = eglCreateContext(display, config, EGL_NO_CONTEXT, context_attribs);
  bool ok = false;
  if (surface != EGL_NO_SURFACE && context != EGL_NO_CONTEXT &&
      eglMakeCurrent(display, surface, surface, context) == EGL_TRUE) {
    const char *gl_vendor = reinterpret_cast<const char *>(glGetString(GL_VENDOR));
    const char *gl_renderer = reinterpret_cast<const char *>(glGetString(GL_RENDERER));
    const char *gl_version = reinterpret_cast<const char *>(glGetString(GL_VERSION));
    if (gl_vendor != nullptr && gl_renderer != nullptr && gl_version != nullptr) {
      *vendor = gl_vendor;
      *renderer = gl_renderer;
      *version = gl_version;
      ok = true;
    }
    eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
  }
  if (context != EGL_NO_CONTEXT) eglDestroyContext(display, context);
  if (surface != EGL_NO_SURFACE) eglDestroySurface(display, surface);
  eglTerminate(display);
  return ok;
}
#endif

void ApplyBaseSettings() {
  // The Windows launcher's own values for the PCSX2 GS (docs/GS-SETTINGS.md), then the game's session file, then the
  // owner's extra lines.
  s_settings.SetIntValue("EmuCore/GS", "Renderer", static_cast<int>(GSRendererType::OGL));
  s_settings.SetIntValue("EmuCore/GS", "accurate_blending_unit", static_cast<int>(AccBlendLevel::High));
  s_settings.SetIntValue("EmuCore/GS", "deinterlace_mode", static_cast<int>(GSInterlaceMode::Automatic));
  s_settings.SetStringValue("EmuCore/GS", "AspectRatio", "16:9");
  s_settings.SetIntValue("EmuCore/GS", "CropLeft", kDisplayCrop[0]);
  s_settings.SetIntValue("EmuCore/GS", "CropTop", kDisplayCrop[1]);
  s_settings.SetIntValue("EmuCore/GS", "CropRight", kDisplayCrop[2]);
  s_settings.SetIntValue("EmuCore/GS", "CropBottom", kDisplayCrop[3]);
  // Texture loading only, as on Windows; dumping is never taken from a settings file.
  s_settings.SetBoolValue("EmuCore/GS", "DumpReplaceableTextures", false);
  s_settings.SetBoolValue("EmuCore/GS", "DumpReplaceableMipmaps", false);
  s_settings.SetBoolValue("EmuCore/GS", "DumpTexturesWithFMVActive", false);
  // No frame limiter: the game's own pacing clock drives the stream, as on Windows.
  s_settings.SetBoolValue("EmuCore/GS", "FrameLimitEnable", false);
  s_settings.SetBoolValue("EmuCore/GS", "VsyncEnable", false);
  s_settings.SetBoolValue("EmuCore/GS", "OsdShowFPS", false);
  s_settings.SetBoolValue("EmuCore/GS", "OsdShowGPU", false);
  s_settings.SetBoolValue("EmuCore/GS", "OsdShowResolution", false);
  s_settings.SetIntValue("EmuCore/GS", "OsdMessagesPos", static_cast<int>(OsdOverlayPos::None));

  // Nothing else of the emulator runs: no inputs, no sound backend, no memory cards, no achievements.
  s_settings.SetBoolValue("InputSources", "SDL", false);
  s_settings.SetBoolValue("InputSources", "XInput", false);
  s_settings.SetStringValue("SPU2/Output", "Backend", "Null");
  Pad::ClearPortBindings(s_settings, 0);
  s_settings.ClearSection("Hotkeys");
  s_settings.SetBoolValue("Achievements", "Enabled", false);
  for (u32 slot = 0; slot < 2; slot++) {
    s_settings.SetBoolValue("MemoryCards", fmt::format("Slot{}_Enable", slot + 1).c_str(), false);
    s_settings.SetStringValue("MemoryCards", fmt::format("Slot{}_Filename", slot + 1).c_str(), "");
  }

  // Logging: the game already sends this process's stderr to the session's game.log (and to logcat).
  s_settings.SetBoolValue("Logging", "EnableSystemConsole", true);
  s_settings.SetBoolValue("Logging", "EnableFileLogging", false);
  s_settings.SetBoolValue("Logging", "EnableTimestamps", true);
  s_settings.SetBoolValue("Logging", "EnableVerbose", true);
}

bool CreateSessionFolders() {
  if (s_data_root.empty()) {
    s_error_text = "no data root given";
    return false;
  }
  for (const char *folder : {"", "cache", "textures", "logs", "resources", "snapshots"}) {
    const std::string path = *folder == '\0' ? s_data_root : Path::Combine(s_data_root, folder);
    if (!FileSystem::DirectoryExists(path.c_str()) && !FileSystem::CreateDirectoryPath(path.c_str(), false)) {
      s_error_text = "cannot create " + path;
      return false;
    }
  }
  return true;
}

void HashParityReadFifo(u32 packet, const u8 *data, u32 qwords) {
  const std::string hash = SHA256Digest::HashHex(data, static_cast<size_t>(qwords) * 16);
  LogLine("GS FIFO parity packet=%u qwords=%u sha256=%s", packet, qwords, hash.c_str());
  static const bool show_bytes = std::getenv("GT4_FLARE_PARITY_FIFO_BYTES") != nullptr;
  if (show_bytes && qwords == 128) {
    constexpr char digits[] = "0123456789abcdef";
    for (u32 offset = 0; offset < 2048; offset += 256) {
      std::array<char, 513> hex{};
      for (u32 i = 0; i < 256; ++i) {
        hex[i * 2] = digits[data[offset + i] >> 4];
        hex[i * 2 + 1] = digits[data[offset + i] & 15];
      }
      LogLine("GS flare FIFO bytes packet=%u offset=%u data=%s", packet, offset, hex.data());
    }
  }
}

void HashParityFrame(u32 packet, bool is_vsync) {
  if (!is_vsync) return;
  if (s_stopping.load()) {
    VMManager::SetState(VMState::Stopping);
    return;
  }

  const u32 frame = ++s_parity_frame;
  u32 width = 0, height = 0;
  std::vector<u32> pixels;
  // This call queues behind the VSync and waits on the GS thread before returning the native-size frame.
  if (!MTGS::SaveMemorySnapshot(0, 0, false, true, &width, &height, &pixels) ||
      width == 0 || height == 0 || pixels.size() != static_cast<size_t>(width) * height) {
    LogLine("GS parity frame=%u packet=%u snapshot_failed", frame, packet);
  } else {
    const std::string hash = SHA256Digest::HashHex(pixels.data(), pixels.size() * sizeof(pixels[0]));
    ++s_parity_hashes;
    LogLine("GS parity frame=%u packet=%u size=%ux%u sha256=%s", frame, packet, width, height, hash.c_str());
  }

  if (frame == s_parity_expected_frames)
    VMManager::SetState(VMState::Stopping);
}

// TASK-230: the CPU thread's allowed cores, watched and (opt-in) kept on the performance cores. The device showed the
// thread ("CPU Thread", the one VMManager pins at boot) allowed on all eight cores and running about 86% on the
// Cortex-A55 cores. The watcher logs every change of the mask so the point where the pin is lost is on record, and
// with `PinCpuThread = true` under [GT4GS] it sets the performance-core mask again whenever the thread differs.
std::atomic<bool> s_pin_cpu_thread{false};
std::atomic<bool> s_pin_vu1_thread{false};  // [GT4GS] PinVu1Thread: the game library's "gt4-vu1" worker

std::uint64_t ThreadAffinityMask(pid_t tid) {
  cpu_set_t set;
  CPU_ZERO(&set);
  if (sched_getaffinity(tid, sizeof(set), &set) != 0) return 0;
  std::uint64_t mask = 0;
  for (unsigned cpu = 0; cpu < 64; ++cpu) {
    if (CPU_ISSET(cpu, &set)) mask |= std::uint64_t{1} << cpu;
  }
  return mask;
}

bool SetThreadAffinityMask(pid_t tid, std::uint64_t mask) {
  cpu_set_t set;
  CPU_ZERO(&set);
  for (unsigned cpu = 0; cpu < 64; ++cpu) {
    if (mask & (std::uint64_t{1} << cpu)) CPU_SET(cpu, &set);
  }
  return sched_setaffinity(tid, sizeof(set), &set) == 0;
}

// Keeps every thread of this process whose name is `name` on `mask`; logs each placement it has to repeat.
void PinNamedThread(const char *name, std::uint64_t mask) {
  DIR *tasks = opendir("/proc/self/task");
  if (tasks == nullptr) return;
  while (const dirent *entry = readdir(tasks)) {
    const pid_t tid = static_cast<pid_t>(std::atoi(entry->d_name));
    if (tid <= 0) continue;
    char path[64];
    std::snprintf(path, sizeof path, "/proc/self/task/%d/comm", static_cast<int>(tid));
    char comm[32] = {};
    if (FILE *file = std::fopen(path, "r")) {
      if (std::fgets(comm, sizeof comm, file) == nullptr) comm[0] = '\0';
      std::fclose(file);
    }
    comm[std::strcspn(comm, "\n")] = '\0';
    if (std::strcmp(comm, name) != 0) continue;
    const std::uint64_t current = ThreadAffinityMask(tid);
    if (current == mask) continue;
    const bool ok = SetThreadAffinityMask(tid, mask);
    LogLine("%s thread %d allowed 0x%llx, pinned to 0x%llx: %s", name, static_cast<int>(tid),
            static_cast<unsigned long long>(current), static_cast<unsigned long long>(mask), ok ? "ok" : "failed");
  }
  closedir(tasks);
}

void WatchCpuThreadAffinity(pid_t tid, const std::atomic<bool> *stop) {
  std::uint64_t last = ~std::uint64_t{0};
  while (!stop->load()) {
    std::uint64_t mask = ThreadAffinityMask(tid);
    const std::uint64_t performance = VMManager::Internal::GetPerformanceClusterAffinityMask();
    if (mask != last) {
      LogLine("cpu thread %d allowed cores 0x%llx (performance cores 0x%llx, pin %s)", static_cast<int>(tid),
              static_cast<unsigned long long>(mask), static_cast<unsigned long long>(performance),
              s_pin_cpu_thread.load() ? "on" : "off");
      last = mask;
    }
    if (s_pin_cpu_thread.load() && performance != 0 && mask != performance) {
      const bool ok = SetThreadAffinityMask(tid, performance);
      LogLine("cpu thread %d pinned to 0x%llx: %s", static_cast<int>(tid), static_cast<unsigned long long>(performance),
              ok ? "ok" : "failed");
      last = ~std::uint64_t{0};  // log the result on the next pass
    }
    if (s_pin_vu1_thread.load() && performance != 0) PinNamedThread("gt4-vu1", performance);
    std::this_thread::sleep_for(std::chrono::milliseconds(250));
  }
}

// Boot the GS-only VM with live stream records or a fixed graphics dump.
void CpuThreadMain() {
  bool ok = false;
  std::string why = "CPU thread did not start";
  std::atomic<bool> stop_affinity_watch{false};
  std::thread affinity_watch;
  if (VMManager::Internal::CPUThreadInitialize()) {
    affinity_watch = std::thread(WatchCpuThreadAffinity, static_cast<pid_t>(syscall(SYS_gettid)), &stop_affinity_watch);
    VMManager::ApplySettings();
    GSDumpReplayer::SetIsDumpRunner(true);

    VMBootParameters params;
    const bool parity = !s_parity_dump_path.empty();
    params.filename = parity ? s_parity_dump_path : "gt4gs-inprocess";
    params.disable_achievements_hardcore_mode = true;

    Error boot_error;
    const VMBootResult result = VMManager::Initialize(params, &boot_error);
    if (result == VMBootResult::StartupSuccess) {
      const u32 expected_parity_frames = parity ? GSDumpReplayer::GetDumpFrameCount() : 0;
      if (parity) {
        s_parity_expected_frames = expected_parity_frames;
        s_parity_frame = 0;
        s_parity_hashes = 0;
        GSDumpReplayer::SetLoopCount(1);
        GSDumpReplayer::SetPacketHook(HashParityFrame);
        GSDumpReplayer::SetReadFifoHook(HashParityReadFifo);
        LogLine("GS parity start expected_frames=%u", expected_parity_frames);
      }
      ok = true;
      s_booted.store(true);
      {
        std::lock_guard lock(s_boot_mutex);
        s_boot_finished = true;
      }
      s_boot_cv.notify_all();

      if (!parity || expected_parity_frames != 0) {
        VMManager::SetState(VMState::Running);
        if (!parity && g_gs_device) g_gs_device->SetGPUTimingEnabled(true);
        while (VMManager::GetState() == VMState::Running) VMManager::Execute();
      }
      if (parity) {
        GSDumpReplayer::SetPacketHook(nullptr);
        GSDumpReplayer::SetReadFifoHook(nullptr);
        LogLine("GS parity end expected_frames=%u observed_frames=%u hashed_frames=%u",
                expected_parity_frames, s_parity_frame, s_parity_hashes);
      }
      VMManager::Shutdown(false);
      LogLine("GS session ended: %llu frames", static_cast<unsigned long long>(GetFrameNumber()));
    } else {
      why = "GS boot failed: " + boot_error.GetDescription();
      ReportFatal(5, why.c_str());
    }
  } else {
    why = "CPU thread initialization failed";
  }

  stop_affinity_watch.store(true);
  if (affinity_watch.joinable()) affinity_watch.join();
  VMManager::Internal::CPUThreadShutdown();
  if (!ok) {
    {
      std::lock_guard lock(s_boot_mutex);
      s_boot_error = why;
      s_boot_finished = true;
    }
    s_boot_cv.notify_all();
  }
  s_finished.store(true);
}

// Boots the GS VM once the game's window has arrived (see gt4gs_start).
void BootIfWaitingForWindow() {
  if (!s_started.load()) return;  // gt4gs_start decides for the window it was given
  bool expected = false;
  if (!s_boot_deferred.compare_exchange_strong(expected, true)) return;
  LogLine("window attached: opening the GS");
  s_cpu_thread = std::thread(CpuThreadMain);
}

// Waits for the boot that gt4gs_start started (or the deferred one).
bool WaitForBoot() {
  std::unique_lock lock(s_boot_mutex);
  const bool finished = s_boot_cv.wait_for(lock, std::chrono::seconds(kBootTimeoutSeconds),
                                           [&] { return s_boot_finished; });
  if (!finished) {
    s_error_text = "the GS did not finish booting within 60 s";
    LogLine("%s", s_error_text.c_str());
    return false;
  }
  if (!s_boot_error.empty()) {
    s_error_text = s_boot_error;
    LogLine("%s", s_error_text.c_str());
    return false;
  }
  return true;
}

// The host stubs below are the ones the owner's fork frontend provides, minus the Windows windowing.
}  // namespace

// --- window ------------------------------------------------------------------------------------------
namespace gt4gs::host {

void SetNativeWindow(void *native_window, std::uint32_t width, std::uint32_t height) {
  {
    std::lock_guard lock(s_window_mutex);
    ANativeWindow *window = static_cast<ANativeWindow *>(native_window);
    if (s_window != nullptr) ANativeWindow_release(s_window);
    s_window = window;
    if (window != nullptr) ANativeWindow_acquire(window);
    if (width > 0 && height > 0) {
      s_window_width = width;
      s_window_height = height;
    }
  }
  s_window_cv.notify_all();
  BootIfWaitingForWindow();
  if (MTGS::IsOpen()) {
    RunOnCpuThread(
        [](void *) {
          if (MTGS::IsOpen()) MTGS::UpdateDisplayWindow();
        },
        nullptr);
  }
}

void DetachNativeWindow() {
  {
    std::lock_guard lock(s_window_mutex);
    if (s_window != nullptr) ANativeWindow_release(s_window);
    s_window = nullptr;
  }
  if (MTGS::IsOpen()) {
    RunOnCpuThread(
        [](void *) {
          if (MTGS::IsOpen()) MTGS::UpdateDisplayWindow();
        },
        nullptr);
  }
}

void ApplyWindowSize(std::uint32_t width, std::uint32_t height) {
  {
    std::lock_guard lock(s_window_mutex);
    if (s_window_width == width && s_window_height == height) return;
    s_window_width = width;
    s_window_height = height;
  }
  if (MTGS::IsOpen()) {
    // CPU thread: called from the CONTROL records, which the replayer processes there.
    MTGS::UpdateDisplayWindow();
    MTGS::ResizeDisplayWindow(width, height, 1.0f);
  }
}

std::optional<WindowInfo> AcquireWindow(bool recreate_window) {
  WindowInfo info;
  std::memset(&info, 0, sizeof(info));
  std::lock_guard lock(s_window_mutex);
  if (s_acquired_window != nullptr) {
    ANativeWindow_release(s_acquired_window);
    s_acquired_window = nullptr;
  }
  if (s_window == nullptr) {
    // Surfaceless: GSDevice handles it by skipping swap-chain creation, and the next attach triggers UpdateDisplayWindow.
    info.type = WindowInfo::Type::Surfaceless;
    return info;
  }
  ANativeWindow_acquire(s_window);
  s_acquired_window = s_window;
  info.type = WindowInfo::Type::Android;
  info.surface_width = s_window_width;
  info.surface_height = s_window_height;
  info.surface_scale = 1.0f;
  info.surface_refresh_rate = s_window_refresh_rate;
  info.window_handle = s_window;
  return info;
}

void ReleaseWindow() {
  std::lock_guard lock(s_window_mutex);
  if (s_acquired_window != nullptr) {
    ANativeWindow_release(s_acquired_window);
    s_acquired_window = nullptr;
  }
}

void RunOnCpuThread(void (*task)(void *), void *argument) {
  if (task == nullptr) return;
  {
    std::lock_guard lock(s_tasks_mutex);
    s_tasks.push_back(HostTask{task, argument});
  }
}

void DrainQueuedTasks() {
  std::vector<HostTask> tasks;
  {
    std::lock_guard lock(s_tasks_mutex);
    tasks.swap(s_tasks);
  }
  for (const HostTask &task : tasks) task.function(task.argument);
}

bool Running() { return s_booted.load(); }

const char *DataRoot() { return s_data_root.c_str(); }

}  // namespace gt4gs::host

// --- Host --------------------------------------------------------------------------------------------
void Host::CommitBaseSettingChanges() {}

void Host::LoadSettings(SettingsInterface &si, std::unique_lock<std::mutex> &lock) {}

void Host::CheckForSettingsChanges(const Pcsx2Config &old_config) {}

bool Host::RequestResetSettings(bool folders, bool core, bool controllers, bool hotkeys, bool ui) { return false; }

void Host::SetDefaultUISettings(SettingsInterface &si) {}

bool Host::LocaleCircleConfirm() { return false; }

std::unique_ptr<ProgressCallback> Host::CreateHostProgressCallback() {
  return ProgressCallback::CreateNullProgressCallback();
}

void Host::ReportInfoAsync(const std::string_view title, const std::string_view message) {
  if (!message.empty()) LogLine("%s: %s", std::string(title).c_str(), std::string(message).c_str());
}

void Host::ReportErrorAsync(const std::string_view title, const std::string_view message) {
  if (!message.empty()) LogLine("ERROR %s: %s", std::string(title).c_str(), std::string(message).c_str());
}

void Host::OpenURL(const std::string_view url) {}

bool Host::CopyTextToClipboard(const std::string_view text) { return false; }

std::string Host::GetTextFromClipboard() { return std::string(); }

void Host::BeginTextInput() {}

void Host::EndTextInput() {}

std::optional<WindowInfo> Host::GetTopLevelWindowInfo() { return gt4gs::host::AcquireWindow(false); }

void Host::OnInputDeviceConnected(const std::string_view identifier, const std::string_view device_name) {}

void Host::OnInputDeviceDisconnected(const InputBindingKey key, const std::string_view identifier) {}

void Host::SetMouseMode(bool relative_mode, bool hide_cursor) {}

void Host::SetMouseLock(bool state) {}

std::optional<WindowInfo> Host::AcquireRenderWindow(bool recreate_window) {
  return gt4gs::host::AcquireWindow(recreate_window);
}

void Host::ReleaseRenderWindow() { gt4gs::host::ReleaseWindow(); }

void Host::BeginPresentFrame() {}

void Host::RequestResizeHostDisplay(s32 width, s32 height) {}

void Host::OnVMStarting() {}

void Host::OnVMStarted() {}

void Host::OnVMDestroyed() {}

void Host::OnVMPaused() {}

void Host::OnVMResumed() {}

void Host::OnGameChanged(const std::string &title, const std::string &elf_override, const std::string &disc_path,
                         const std::string &disc_serial, u32 disc_crc, u32 current_crc) {
  LogLine("game: title '%s', serial '%s'", title.c_str(), disc_serial.c_str());
}

void Host::OnPerformanceMetricsUpdated() {}

void Host::OnSaveStateLoading(const std::string_view filename) {}

void Host::OnSaveStateLoaded(const std::string_view filename, bool was_successful) {}

void Host::OnSaveStateSaved(const std::string_view filename) {}

void Host::RunOnCPUThread(std::function<void()> function, bool block) {
  // std::function cannot cross the C-style task queue; the frontend is the only caller and it uses a lambda with no
  // captures for the window refresh, so a heap copy with a trampoline is used instead.
  struct Task {
    std::function<void()> function;
    static void Call(void *argument) { static_cast<Task *>(argument)->function(); }
  };
  auto *task = new Task{std::move(function)};
  gt4gs::host::RunOnCpuThread(&Task::Call, task);
}

void Host::RefreshGameListAsync(bool invalidate_cache) {}

void Host::CancelGameListRefresh() {}

bool Host::IsFullscreen() { return true; }

void Host::SetFullscreen(bool enabled) {}

void Host::RequestExitApplication(bool allow_confirm) {}

void Host::RequestExitBigPicture() {}

void Host::RequestVMShutdown(bool allow_confirm, bool allow_save_state, bool default_save_state) {
  VMManager::SetState(VMState::Stopping);
}

void Host::OnAchievementsLoginSuccess(const char *username, u32 points, u32 sc_points, u32 unread_messages) {}

void Host::OnAchievementsLoginRequested(Achievements::LoginRequestReason reason) {}

void Host::OnAchievementsHardcoreModeChanged(bool enabled) {}

void Host::OnAchievementsRefreshed() {}

bool Host::HasNativeAchievementNotifications() { return false; }

void Host::OnAchievementNotification(const char *key, float duration, const char *title, const char *message,
                                     const char *badge_path) {}

bool Host::InBatchMode() { return false; }

bool Host::InNoGUIMode() { return false; }

bool Host::ShouldPreferHostFileSelector() { return false; }

void Host::OpenHostFileSelectorAsync(std::string_view title, bool select_directory, FileSelectorCallback callback,
                                      FileSelectorFilters filters, std::string_view initial_directory) {
  callback(std::string());
}

int Host::LocaleSensitiveCompare(std::string_view lhs, std::string_view rhs) {
  const int res = std::strncmp(lhs.data(), rhs.data(), std::min(lhs.size(), rhs.size()));
  if (res != 0) return res;
  return lhs.size() > rhs.size() ? 1 : (lhs.size() < rhs.size() ? -1 : 0);
}

std::optional<u32> InputManager::ConvertHostKeyboardStringToCode(const std::string_view str) { return std::nullopt; }

std::optional<std::string> InputManager::ConvertHostKeyboardCodeToString(u32 code) { return std::nullopt; }

const char *InputManager::ConvertHostKeyboardCodeToIcon(u32 code) { return nullptr; }

BEGIN_HOTKEY_LIST(g_host_hotkeys)
END_HOTKEY_LIST()

void Host::PumpMessagesOnCPUThread() { gt4gs::host::DrainQueuedTasks(); }

s32 Host::Internal::GetTranslatedStringImpl(const std::string_view context, const std::string_view msg, char *tbuf,
                                            size_t tbuf_space) {
  if (msg.size() > tbuf_space) return -1;
  if (msg.empty()) return 0;
  std::memcpy(tbuf, msg.data(), msg.size());
  return static_cast<s32>(msg.size());
}

std::string Host::TranslatePluralToString(const char *context, const char *msg, const char *disambiguation, int count) {
  std::string ret(msg);
  const std::string replacement = std::to_string(count);
  for (;;) {
    const std::string::size_type pos = ret.find("%n");
    if (pos == std::string::npos) break;
    ret.replace(pos, 2, replacement);
  }
  return ret;
}

// --- the C ABI (gt4gs_api.h) -------------------------------------------------------------------------
extern "C" {

int gt4gs_start(const Gt4gsStartInfo *info) {
  if (s_started.load()) return 0;
  if (info == nullptr) {
    s_error_text = "gt4gs_start: no info";
    return -1;
  }
  s_data_root = info->data_root != nullptr ? info->data_root : "";
  s_config_path = info->config_path != nullptr ? info->config_path : "";
  s_overrides_path = info->overrides_path != nullptr ? info->overrides_path : "";
  s_serial = info->serial != nullptr && *info->serial != '\0' ? info->serial : "SCUS-97328";
  s_preferred_backend = info->preferred_backend;
  s_log_performance = info->log_performance != 0;
  SetHudMode(info->hud_mode);
  s_error_text.clear();
  s_started.store(true);

  LogLine("%s starting; data root %s", kVersion, s_data_root.c_str());
  if (!CreateSessionFolders()) return -1;

  EmuFolders::AppRoot = s_data_root;
  EmuFolders::DataRoot = s_data_root;
  EmuFolders::Resources = Path::Combine(s_data_root, "resources");
  EmuFolders::UserResources = EmuFolders::Resources;
  if (!FileSystem::FileExists(Path::Combine(EmuFolders::Resources, "GameIndex.yaml").c_str()))
    LogLine("no GameIndex.yaml under %s: the GameDB GS fixes for %s do not apply", EmuFolders::Resources.c_str(),
            s_serial.c_str());

  Host::Internal::SetBaseSettingsLayer(&s_settings);
  VMManager::SetDefaultSettings(s_settings, true, true, true, true, true);
  ApplyBaseSettings();

  // Folders first (they create cache/, textures/ and logs/ under the data root), then the two settings files.
  EmuFolders::LoadConfig(s_settings);
  EmuFolders::EnsureFoldersExist();
  VMManager::Internal::LoadStartupSettings();

  // No JIT (owner, 2026-11-06; the project rule): this library maps no executable code memory, so the emulator
  // initializes no recompiler provider and the GS software rasterizer (used for small texture copies in the hardware
  // renderer) takes its C++ path. The line is the proof that no code arena exists at run time.
#ifdef GT4GS_NO_JIT
  LogLine("no JIT: GT4GS_NO_JIT build; executable code memory %s",
          SysMemory::HasCodeMemory() ? "PRESENT (unexpected)" : "absent");
#else
  LogLine("WARNING: this library was built WITH the JIT enabled");
#endif

  ApplyIniFile(s_config_path.c_str(), false);
  ApplyIniFile(s_overrides_path.c_str(), false);

  // Both files are applied after the folders were read, and they name the textures folder the GS loads replacements
  // from: read the folders again, then log the pack so game.log shows what the player picked on the phone.
  EmuFolders::LoadConfig(s_settings);
  LogTextureReplacements();

  // A build without Vulkan always runs the GLES back end (ARMSX2's own Android default); the setting is written so the
  // library's choice is visible in the log and in the shared settings file.
  const bool have_vulkan = gt4gs_has_vulkan() != 0;
  GSRendererType renderer = have_vulkan ? GSRendererType::VK : GSRendererType::OGL;
  switch (s_preferred_backend) {
    case 0: renderer = GSRendererType::OGL; break;
    case 1:
      if (have_vulkan) {
        renderer = GSRendererType::VK;
      } else {
        // Asked for Vulkan, but this library carries only the OpenGL ES back end: say so and keep a picture.
        LogLine("Vulkan was requested but this library has no Vulkan back end (no shader compiler built in); "
                "staying on OpenGL ES");
        renderer = GSRendererType::OGL;
      }
      break;
    case 2: renderer = GSRendererType::Null; break;  // deviceless: no GPU context and no picture, a diagnosis path
    default:
      // Auto (TASK-186 round 7, owner 2026-11-06): ARMSX2's own per-GPU rule, not "Vulkan whenever it is built".
      // The rule is decided from the GL identity, which the Android app normally probes before the emulator starts;
      // here the library probes it itself with a 1x1 pbuffer, then asks GSUtil (Adreno, Mali Valhall v9/v11 and
      // MT6897 -> Vulkan; OpenGL ES elsewhere). The decision and the GPU are logged, so game.log says why.
      if (have_vulkan) {
        std::string gl_vendor;
        std::string gl_renderer;
        std::string gl_version;
        if (QueryGlIdentity(&gl_vendor, &gl_renderer, &gl_version)) {
          const bool prefer_vulkan = GSUtil::AndroidAutoPrefersVulkan(gl_vendor, gl_renderer, gl_version);
          renderer = prefer_vulkan ? GSRendererType::VK : GSRendererType::OGL;
          LogLine("API auto: %s -> %s (%s)", gl_renderer.c_str(), prefer_vulkan ? "Vulkan" : "OpenGL ES",
                  GSUtil::AndroidAutoRendererReason());
        } else {
          // No GL identity: keep the build's own default and say so; the GPU tables still apply once the GS starts.
          LogLine("API auto: GL identity unavailable -> Vulkan (the library's default)");
        }
      } else {
        renderer = GSRendererType::OGL;
      }
      break;
  }
  const char *const malisx2 = std::getenv("GT4_GS_MALISX2");
  if (malisx2 && std::strcmp(malisx2, "1") == 0) {
#if defined(ARMSX2_USE_ADRENOTOOLS)
    Dl_info library{};
    const bool located = dladdr(&s_started, &library) != 0 && library.dli_fname;
    if (!located || renderer != GSRendererType::VK) {
      s_error_text = "malisx2 requires Vulkan and an extracted GT4GS library";
      return -1;
    }
    const std::string directory(Path::GetDirectory(library.dli_fname));
    if (directory.empty() || directory.find('!') != std::string::npos) {
      s_error_text = "malisx2 requires extracted APK native libraries";
      return -1;
    }
    Vulkan::SetCustomDriverPath(directory.c_str(), "libvulkan_malisx2.so", nullptr, directory.c_str(), true);
    LogLine("Vulkan: malisx2 requested (required)");
#else
    s_error_text = "malisx2 requires a GT4GS build with custom Vulkan driver support";
    return -1;
#endif
  }
#if defined(ARMSX2_USE_ADRENOTOOLS)
  else {
    Vulkan::SetCustomDriverPath(nullptr, nullptr, nullptr, nullptr, false);
  }
#endif
  s_settings.SetIntValue("EmuCore/GS", "Renderer", static_cast<int>(renderer));
  switch (renderer) {
    case GSRendererType::VK: s_renderer_name = "Vulkan"; break;
    case GSRendererType::Null: s_renderer_name = "Null (deviceless)"; break;
    default: s_renderer_name = "OpenGL ES"; break;
  }

  const bool queue_timing = s_settings.GetBoolValue("GT4GS", "QueueTiming", false);
  s_pin_cpu_thread.store(s_settings.GetBoolValue("GT4GS", "PinCpuThread", false));
  s_pin_vu1_thread.store(s_settings.GetBoolValue("GT4GS", "PinVu1Thread", false));
  const std::uint32_t frames_in_flight = s_settings.GetStringValue("GT4GS", "FramesInFlight") == "3"
                                           ? 3 : QueueSource::kDefaultFramesInFlight;
  s_parity_dump_path.clear();
  const char *const parity = std::getenv("GT4_GS_PARITY_REPLAY");
  if (parity && std::strcmp(parity, "1") == 0) {
    s_parity_dump_path = Path::Combine(s_data_root, "gt4-parity-input.gs.zst");
    s_source.reset();
    s_stopping.store(false);
    LogLine("GS parity input: %s", s_parity_dump_path.c_str());
  } else {
    s_source = std::make_unique<QueueSource>(s_serial, queue_timing, frames_in_flight);
    LogLine("graphics transport frames in flight: %" PRIu32, frames_in_flight);
    if (queue_timing) LogLine("queue timing enabled (60 posted VSyncs per report)");
  }
  SetStream(s_source.get(), s_renderer_name.c_str(), kVersion);

  gt4gs::host::SetNativeWindow(info->native_window, info->surface_width, info->surface_height);

  // The GL context is created with the game's window, never on a surfaceless one. The game starts the renderer at its
  // first GS hook and attaches the window immediately after, in the same call, so the boot is deferred to the attach.
  {
    std::lock_guard lock(s_window_mutex);
    if (s_window == nullptr) {
      LogLine("waiting for the game window before opening the GS");
      return 0;
    }
  }

  {
    std::lock_guard lock(s_boot_mutex);
    s_boot_finished = false;
    s_boot_ok = false;
    s_boot_error.clear();
  }
  {
    std::lock_guard lock(s_window_mutex);
    if (s_window != nullptr) {
      s_boot_deferred.store(true);
      s_cpu_thread = std::thread(CpuThreadMain);
    } else {
      s_boot_deferred.store(false);
    }
  }
  if (!s_boot_deferred.load()) {
    LogLine("GS set up; it opens with the game window");
    return 0;
  }
  if (!WaitForBoot()) return -1;
  LogLine("GS ready: %s, serial %s, performance HUD %s", s_renderer_name.c_str(), s_serial.c_str(),
          HudMode() == 0 ? "off" : (HudMode() == 1 ? "fps only" : "full"));
  return 0;
}

void gt4gs_attach_window(void *native_window, uint32_t width, uint32_t height) {
  if (!s_started.load()) return;
  LogLine("window %p %ux%u", native_window, width, height);
  gt4gs::host::SetNativeWindow(native_window, width, height);
}

void gt4gs_resize(uint32_t width, uint32_t height) {
  if (!s_started.load()) return;
  gt4gs::host::ApplyWindowSize(width, height);
}

void gt4gs_detach_window(void) {
  if (!s_started.load()) return;
  LogLine("window detached");
  gt4gs::host::DetachNativeWindow();
}

void gt4gs_gif(int path, const void *data, uint32_t bytes) {
  if (s_source == nullptr || data == nullptr || bytes == 0) return;
  s_source->PushGif(path, data, bytes);
}

void gt4gs_gif_flare(const void *data, uint32_t bytes, uint32_t generation, uint16_t pixel) {
  if (s_source == nullptr || data == nullptr || bytes == 0) return;
  s_source->PushGif(1, data, bytes, generation, pixel);
}

void gt4gs_privileged(uint32_t address, uint64_t value) {
  if (s_source == nullptr) return;
  s_source->PushPrivileged(address, value);
}

void gt4gs_vsync(int odd_field) {
  if (s_source == nullptr) return;
  s_source->PushVsync(odd_field != 0);
  if (const auto timing = s_source->TakeTimingWindow()) LogQueueTiming(*timing);
}

int gt4gs_read_fifo(void *data, uint32_t qwords) {
  return gt4gs_read_fifo_tagged(data, qwords, 0);
}

int gt4gs_read_fifo_tagged(void *data, uint32_t qwords, uint32_t flare_generation) {
  if (s_source == nullptr) {
    if (data != nullptr) std::memset(data, 0, static_cast<std::size_t>(qwords) * 16u);
    return 0;
  }
  return s_source->PushReadFifo(static_cast<std::uint8_t *>(data), qwords, flare_generation) ? 1 : 0;
}

uint64_t gt4gs_read_flare_gpu_only(uint32_t generation) {
  if (s_source == nullptr || generation == 0) return 0;
  return s_source->PushReadFifoNoWait(128, generation);
}

Gt4gsFlareReadResult gt4gs_read_flare_table(void *data, uint32_t generation) {
  if (s_source == nullptr) return GT4GS_FLARE_READ_FAILED;
  return s_source->PushFlareRead(static_cast<std::uint8_t *>(data), generation);
}

uint64_t gt4gs_read_fifo_nowait(uint32_t qwords) {
  if (s_source == nullptr) return 0;
  return s_source->PushReadFifoNoWait(qwords);
}

void gt4gs_reset(int kind) {
  if (s_source == nullptr) return;
  s_source->PushReset(static_cast<std::uint32_t>(kind), kind == 2 ? 0xeu : 0u);
}

void gt4gs_gif_reset(void) {
  if (s_source == nullptr) return;
  s_source->PushReset(2, 0xeu);
}

void gt4gs_display_aspect(int fill, uint32_t ratio_millionths) {
  if (s_source == nullptr) return;
  (void)ratio_millionths;  // the ARMSX2 presenter fills the window at the configured aspect ratio
  gs_stream::ControlPayload control{};
  control.kind = 7;  // protocol 1.3 display_aspect
  control.args[0] = fill != 0 ? 1u : 0u;
  s_source->PushControl(control);
}

void gt4gs_finish(void) {
  if (!s_started.load()) return;
  LogLine("finishing");
  if (!s_finished.load()) {
    if (s_source != nullptr)
      s_source->PushShutdown();
    else
      s_stopping.store(true);
  }
  if (s_cpu_thread.joinable()) s_cpu_thread.join();
  s_started.store(false);
  LogLine("finished");
}

const char *gt4gs_last_error(void) { return s_error_text.c_str(); }

const char *gt4gs_version(void) { return kVersion; }

const char *gt4gs_renderer_name(void) { return s_renderer_name.c_str(); }

int gt4gs_has_vulkan(void) {
#ifdef ENABLE_VULKAN
  return 1;  // the Vulkan back end is compiled in, with shaderc for its run-time shader compilation
#else
  return 0;  // OpenGL ES only
#endif
}

}  // extern "C"
