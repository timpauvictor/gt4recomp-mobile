# GT4Recomp for Android: how the APK is built

TASK-180 (docs/ANDROID-PORT-PLAN.md). The Android app is the PC launcher (Tauri 2) as its main activity plus the game as
one native library, `libgt4.so`, run by a second activity (SDL3's `SDLActivity`) in its own `:game` process. The
launcher always opens first; Play starts the game with the same launch contract the Windows launcher gives
`gt4vulkan.exe` (arguments, and the game.ini values as environment). Nothing game-derived is committed: the translated
units, the capsules, the generated VU code, the built libraries and the APK stay under `build/` or `private/`.

Where things are:

| Piece | Where |
|---|---|
| The app (Gradle project, manifest, activities, Kotlin bridge) | `launcher/crates/gt4l-tauri/gen/android/` |
| The launcher's Android side (Rust) | `launcher/crates/gt4l-tauri/src/android.rs`, `gt4l_core::platform` (what Android offers) |
| The game library build | `android/native/` (`configure-android.cmd`, `CMakeLists.txt`) |
| Staging the game libraries into the app | `android/stage-native-libs.cmd` |
| The app icons (from the PC art) | `android/tools/make_icons.py` |
| Emulator procedure | `docs/ANDROID-EMULATOR.md` |

## Retroid replay smoke test

Run from the checkout with Python 3.10+, ADB, and ImageMagick 7. Use the installed
GT4Recomp APK with the English UI, a 1334×750 landscape display, and at least one
saved game replay. Close any open GT4Recomp game session first.

```sh
python3 android/tools/start_replay.py --serial <adb-serial>
```

The default reference directory is `private/retroid-evidence/replay-navigation/`.
It holds the PNGs from the supervised pass, which stay local. Use `--references`
to point to another directory with the same checkpoint filenames. Use
`--magick` if the ImageMagick executable is outside PATH. Each run saves a log
and screenshots under `private/retroid-evidence/replay-runs/`. A successful
run leaves the first replay playing with the current launcher settings.

## Retroid B-Spec World Circuits

List the eight courses verified on the Retroid or run an unattended Arcade
Single Race with the Ford Mustang GT '05.

```sh
python3 android/tools/start_bspec.py --list-tracks
python3 android/tools/start_bspec.py --serial <adb-serial> --track "Laguna Seca"
python3 android/tools/start_bspec.py --serial <adb-serial> --track 3 --stage-only
python3 android/tools/start_bspec.py --serial <adb-serial> --track 5 --capture-seconds 70
```

The runner defaults to GT4-dev and uses the game's configured renderer and
scale. Use `--target stable` for the standard app. `--stage-only` stops at the
grid with Director's Mode selected. `--restart` explicitly allows closing an
existing session of the selected package. A full run leaves the game on
Results and does not save a replay. Use `--capture-seconds` for a fixed
profiling window from the first verified broadcast view. The timed capture
leaves the race playing and saves a `race-window-end.png` checkpoint.

ADB, ImageMagick 7 and the 1334×750 private reference sets are required.
`--references` supplies the existing replay-navigation launcher and title
references. `--bspec-references` defaults to
`private/retroid-evidence/bspec-research/` and contains the supervised menu
screenshots and `world-inventory/1.png` through `8.png`. The runner recognizes
the highlighted thumbnail before confirming it. If a course is locked or
the local carousel does not match, it stops with a diagnostic screenshot.

Under `private/retroid-evidence/bspec-runs/`, each run records screenshot
checkpoints, the selected course, process log, Android monotonic markers,
and `surfaceflinger-frame-times.tsv` in the same format as the replay lab.
The timestamps include the transition into the race. Use the screen markers
when separating setup time from racing time. The runner writes each marker
to disk immediately. `game.log` includes the Vulkan wait and shader tags
when the installed renderer emits them.

Compare fixed windows using the game race-camera marker and each run's PID.

```sh
python3 android/tools/analyze_bspec_windows.py "$baseline_run" "$candidate_run" \
  --window 0 10 --window 10 35
```

The JSON reports actual coverage, long presentation gaps, and overlapping
Vulkan downloads and shader misses when the trace has those records.
Use `--log` with one run for an external GPU/logcat capture. An overlap
shows timing proximity. For direct submit-to-present attribution use
`analyze_vulkan_display_timing.py`.

## Toolchain (exact versions)

| Piece | Version | Where |
|---|---|---|
| NDK | 26.1.10909125 | `%LOCALAPPDATA%\Android\Sdk\ndk\26.1.10909125` |
| CMake, Ninja | CMake 3.22+ (4.3.1 used), Ninja 1.13 | PATH |
| Android platform, build-tools | android-36, build-tools 36.1.0 | SDK |
| JDK | Eclipse Adoptium 21.0.11 | `C:\Program Files\Eclipse Adoptium\jdk-21.0.11.10-hotspot` |
| Gradle, Android Gradle Plugin, Kotlin | 8.14.3 (wrapper), AGP 8.11.0, Kotlin 1.9.25 (as `cargo tauri android init` writes them) | `gen/android` |
| Rust | the launcher's toolchain plus `aarch64-linux-android` (and `x86_64-linux-android` for the emulator) | rustup |
| Tauri CLI | `cargo-tauri` 2.x matching the launcher's `tauri` crate | `cargo install tauri-cli` |
| SDL3 | 3.4.18, `SDL3-devel-3.4.18-android.zip` (sha256 `e09e4d6593335d089ba124375e8b8abd0fd75173dffcd2c17012b45af121d4e9`, git `829a65d7`); its `SDL3-3.4.18.aar` sha256 `bea5cbd6ec56a247196d70c3626860e0d6f36163e562e20a33041bee2fb339f8` | `private/tooling/sdl3-3.4.18-android/` |
| Windows build (for the CoreGS 2.0 shaders) | any `GT4_HW_GS=ON` build of the same commit | e.g. `build/t180-v200` |

### Reusable GPU replay and analysis

The navigation smoke uses `start_replay.py`. For a timed benchmark,
use `android/tools/start_replay_timed.py` from this checkout.
The GPU capture wrapper takes that Python file as its `--replay-runner`
argument and launches it with the same interpreter.

```sh
runner="$PWD/android/tools/start_replay_timed.py"
python3 "$runner" --help
```

Both private screenshot reference sets are required. The dev runner uses
`private/retroid-evidence/replay-navigation-dev/` and falls back to
`private/retroid-evidence/replay-navigation/` for shared checkpoints.
To rotate archived runs, set `--archive-dir` or put the path in
`private/retroid-evidence/archive-dir.txt`.

#### Run the benchmark

Use `adb devices` to identify the Retroid. Set `serial` to its serial and
`magick` to the ImageMagick 7 executable. On the lab host that binary is
`/nix/store/0qdxkid681vmg63xsyc6y1pnpffbrxg5-imagemagick-7.1.2-35/bin/magick`.
Use the installed GT4-dev package `io.github.moesuito.gt4localx` with an
English UI and 1334×750 landscape display. Put the intended replay on the
dev card. The lab's Laguna Seca replay is the second visible row, which is
the dev runner's default. Set 2× Vulkan in the launcher before benchmarking.
Keep the APK, options and replay fixed across variants.

Close any active game session before running the direct command. The
launcher uses a heartbeat file to detect a live game, so after an authorized
force-stop, give the heartbeat several seconds to expire before relaunching.

```sh
runs="$PWD/private/retroid-evidence/replay-runs"
python3 "$runner" --target dev --serial "$serial" --magick "$magick" \
  --capture-seconds 60 --display-timing --output "$runs"
```

The runner opens the launcher, presses Play, verifies the title and Replay
Theater checkpoints, checks the replay identity and waits for playback to
advance. It starts an F7 interval, collects SurfaceFlinger presentation
timestamps during it, and reads the F8 report. It prints the run directory
after `Evidence:` and leaves the replay playing. Use `--replay-row` on
the direct runner to choose another row with matching reference images.
For a lightweight pacing A/B, omit `--telemetry` and `--perfetto` and
remove experimental GPU timing flags from the dev app's `debug.env` for
both runs. Preserve the original file for restoration after testing.

Each timed run saves `run.log`, screenshots, `run-metadata.json`,
`summary.json`, and, with display timing, `present-times-ns.txt` and
`surfaceflinger-frame-times.tsv`. Read `summary.json` first for game
VBlanks/s, display gaps over 20 ms, display p95, audio underruns and
graphics drain. With the lab's NAS archive destination configured, the
runner retains the newest ten completed runs locally and compresses older
runs to the NAS after verifying the archive. Archive transfer can continue
after the `Evidence:` line.

#### Collect GPU timing and Perfetto

```sh
python3 android/tools/capture_gpu_replay.py --restart --serial "$serial" \
  --mode frame --replay-runner "$runner" --magick "$magick" \
  --output "$runs" --trace-processor /tmp/gt4-perfetto/trace_processor
```

The wrapper temporarily sets the probe in the dev app's external
`debug.env`, starts detached Perfetto and logcat, and invokes the timed
runner with `--target dev --capture-seconds 60 --display-timing`.
The timed runner's dev row default applies. `--seconds` changes the
measurement duration. `--restart` sends Home and force-stops GT4-dev
before capture. Use it only when the session can be interrupted. Omit
it when GT4-dev is already closed. Choose `frame` for the lightest GPU
timing mode. `stage`, `scene`, `renderpass` and `traffic` add detail
and require the corresponding renderer probe in the installed APK.

The wrapper saves the trace and Vulkan log under the run's `telemetry/`
directory and restores the original debug settings. It leaves periodic
ADB telemetry off. If device loss prevents restoration, preserve
`.gpu-debug.env.backup` in the output root and restore it to the dev
app's external `debug.env` before the next capture. An existing run's
`telemetry/capture.pbtxt` is the Perfetto configuration, while the
timed runner is the Python file resolved above.

Reanalyze a saved trace without ADB:

```sh
python3 android/tools/analyze_gpu_capture.py "$runs/run-EXAMPLE" \
  --trace-processor /tmp/gt4-perfetto/trace_processor
```

The analyzer checks scheduler coverage and trace loss. For calibrated
present-ID captures, use `analyze_vulkan_display_timing.py`. For
simpleperf analysis, use `export_simpleperf_samples.py` and
`analyze_renderer_stack_profile.py`. Their command-line help and the
[device investigation journal](../docs/journal/2026-11-29.md#retroid-2x-performance-findings)
describe the required inputs and evidence limits.

#### App-scoped malisx2 on the Retroid

Build the ARM64 `libvulkan_malisx2.so` in the lab's [malisx2 fork](https://github.com/timpauvictor/malisx2). For the renderer, configure
the lab build with `-DGT4GS_ADRENOTOOLS_SOURCE=/absolute/path/to/libadrenotools`.
The tested source is [libadrenotools 8fae8ce](https://github.com/bylaws/libadrenotools/tree/8fae8ce254dfc1344527e05301e43f37dea2df80)
with its pinned submodule initialized. Set `GT4GS_FRONTEND_DIR` to the checkout's
`android/armsx2gs` to pick up the driver selector. Build `gt4gs` and
`main_hook`. The latter also builds `hook_impl`.

Use the installed GT4-dev APK as the base. Keep a copy for rollback. Package
the four libraries and enable native library extraction with the helper.

```sh
python3 android/tools/package_malisx2_dev_apk.py \
  "$base_apk" "$renderer" "$driver" "$main_hook" "$hook_impl" "$unsigned_apk"
```

Align and sign with the existing GT4-dev key, verify the package and
certificate, and use `adb install -r` to preserve the dev replay card.
Save the original external `debug.env`, then add `GT4_GS_MALISX2=1` for the
candidate session with the ARMSX2 Vulkan backend. A requested driver load
must succeed. Check for `VK: driver is malisx2` and the swapchain line in
the same game process. Remove the setting and start a fresh game process
to use the stock driver again.

For hitch diagnosis, set `GT4_VULKAN_TFX_HITCH_TRACE=1` in a build that
includes the trace. The log identifies TFX builds taking 20 ms or more
and splits shader-module work from the final pipeline call. Use a fresh
absolute `[Folders] Cache` path in a separate GS overrides INI to
inspect cold and warm starts without clearing the usual cache.

Set `GT4_VULKAN_WAIT_TIMING=1` for the readback attribution trace.
Under `GT4VulkanTiming`, `gs_fifo` records the guest request's frame,
qword count and duration. `vk_readback` records whether the Vulkan
download submitted a command buffer or waited for an existing fence.
Both log monotonic nanosecond timestamps for Perfetto correlation.
With the FIFO service probe present, `gs_fifo_phase` marks when the GS
thread starts servicing the request and times its drain, overlap checks
and local-memory work. Run `analyze_fifo_shader_waits.py` on a monotonic
log to separate the time before GS service from the Vulkan download.
Add `GT4_GS_FIFO_DIGEST=1` on a build with the FIFO identity probe to
include the SHA-256 of each 128-qword reply and the lead time from its
local-to-host transfer setup. The analyzer groups these under
`fifo_identity` and includes the transfer descriptor when the service
logged one. Use the digest for correctness experiments and turn it off
for display timing comparisons.

The Android hybrid TFX experiment covers the two alpha encodings
observed in Infineon and the Motegi grid. `GT4_VULKAN_HYBRID_TFX=1`
prebuilds the compatible fallback pipelines and uses one worker for
specialization. With wait logging enabled,
`GT4_VULKAN_TFX_CONTROLLED_MISS=1` bypasses the SPIR-V pack for the two
original fragment hashes. `GT4_VULKAN_HYBRID_TFX_VERIFY=1` keeps the
fallback bound for that family during fixed-input parity playback.
Require a `vk_tfx_hybrid verify` event from the candidate before
crediting the parity result. The original shader sources and pack
identity remain valid for other draws.

For a readback-kick A/B, set `GT4_VULKAN_READBACK_KICK_PASSES` to a
positive pass count. The default is eight. The largest unsigned 32-bit
value effectively suppresses the proactive kick while keeping required
readback submits. With wait timing enabled, `vk_readback_kick` records
each proactive submission.

`GT4_VULKAN_WARM_SHADERC=1` primes the compiler at Vulkan startup with
a throwaway fragment shader using the same GLSL 460 core version as TFX.
The throwaway shader stays outside the SPIR-V cache. For a seed-only test, place the matching build's
`gs_packs/` directory under an absolute seed root and set
`GT4_VULKAN_CACHE_SEED=/absolute/seed-root` in `debug.env`. Use a separate,
app-writable `[Folders] Cache` directory in the GS overrides INI. For each
missing destination pack, GT4 validates the corresponding seed and writes
the entries through its regular cache writer. Existing local packs take
precedence, and the seed is read-only. The seed supplies SPIR-V and
pipeline selectors. Bundled Android SPIR-V packs survive renderer-only
rebuilds when the compiler archive and compile options match. Older packs
use a different stamp and take one run to repopulate. Pipeline selectors
retain their renderer-build identity. Vulkan builds pipelines on the device
and manages its own driver cache blob.

For a cold-cache compiler comparison on the Retroid, set
`GT4_VULKAN_SHADERC_NO_OPTIMIZE=1` in the dev environment. The Vulkan
renderer skips shaderc's SPIR-V optimization passes while retaining
GLSL-to-SPIR-V compilation. This mode uses its own SPIR-V packs and
driver-cache stamp. Use matching seed packs and compare rendered
output and warm GPU timings before basing a device profile on it.

`GT4_VULKAN_DEFER_UNUSED_FILTERS=1` skips startup pipelines for disabled
CAS, SGSR and FSR1 on the Android Vulkan lab build. A configured filter
still initializes during renderer startup. A later filter selection
can initialize its pipeline on first use.

#### Lab renderer builds and correctness checks

The Linux lab can rebuild and replace just `libgt4gs.so` in the private
GT4-dev APK. The configured ARM64 build directory is
`/tmp/gt4-gs-build-tools/renderer`. Its CMake source is the checkout's
`third_party/armsx2` Android entry point and the active
`GT4GS_FRONTEND_DIR` points to this checkout's `android/armsx2gs`.
Verify both paths in `CMakeCache.txt` before building. If an older lab
build points to a staging directory, reconfigure it to use the intended
frontend checkout before packaging.

On this host the private helper
`private/retroid-evidence/gs-packaged-smoke/rebuild-install.sh` takes the
ADB serial and an optional base APK. It builds the renderer, packages and
signs the dev APK with the existing lab key, checks the package identity
and installs it in place. Close the dev game before using the helper.
The script prints the final APK path. Preserve the installed package
and signing identity so the dev memory card and replay remain accessible.

To validate a renderer change, use the same 2× graphics dump with the
candidate off and on in fresh processes. The dump playback setup and
`compare_gs_parity.py` invocation are in the
[parity baseline notes](../docs/journal/2026-11-29.md#retroid-gs-dump-playback-baseline).
For a dump with FIFO reads, pass `--fifo-count N` to require the same
reply packet indices, sizes and byte hashes in both runs. A matching
reply can come from restored GS memory, so validate live candidate
coverage using its own trace before counting a parity pass.
Require evidence the new code ran before counting a pixel match as
candidate coverage. Disable dump replay before using the timed replay
runner, which expects the game's normal title menu. Compare the
candidate with live controls using game VBlanks/s and display gaps
over 20 ms. Compare display p95, audio underruns and graphics drain
as supporting metrics.

## Build (arm64-v8a for phones; `x86_64` for the emulator the same way)

From the repository root, in a normal `cmd` (the NDK brings its own clang):

```
rem 1. The translated v2.00 units (rc14b, hooked) and the CoreGS 2.0 shaders as C++ from the Windows build.
set GT4_EE_UNITS_DIR=C:/Antigravity/gt4-wt-180-android/build/android-inputs/v200-units-rc14b
set GT4_HW_SHADER_CPP_DIR=C:/Antigravity/gt4-wt-180-android/build/t180-v200/native/hw_gs/shaders
rem 2. libgt4.so (configure checks every capsule against docs/inputs and prints the units' combined SHA-256).
android\native\configure-android.cmd arm64-v8a build\android-arm64
rem 3. Stage libgt4.so (line tables stripped, symbol table kept), libSDL3.so, libc++_shared.so and the SDL3 AAR into the app.
android\stage-native-libs.cmd arm64-v8a build\android-arm64
rem 4. The launcher library and the APK, signed with the release key (kept out of git, see below).
set ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk
set NDK_HOME=%LOCALAPPDATA%\Android\Sdk\ndk\26.1.10909125
set JAVA_HOME=C:\Program Files\Eclipse Adoptium\jdk-21.0.11.10-hotspot
set GT4_RELEASE_LABEL=rc14
set GT4_SDL3_ANDROID_ROOT=C:\Antigravity\gt4-staticrecomp\private\tooling\sdl3-3.4.18-android
set GT4_ANDROID_SIGNING=C:\Antigravity\gt4-staticrecomp\private\android-signing\gt4recomp-release.properties
cd launcher\crates\gt4l-tauri
cargo tauri android build --target aarch64 --apk --ci
```

Output: `launcher\crates\gt4l-tauri\gen\android\app\build\outputs\apk\universal\release\app-universal-release.apk`
(`--target x86_64` for the emulator; both targets in one call make one APK with both ABIs once both are staged).

- **Spec II needs a runtime capsule with `sif.cpp`** (TASK-180b). `libgt4spec2.so` is `GT4_TARGET=spec2`, and its
  `GT4_PERF_RUNTIME_SOURCE` must carry the TASK-100 S7b IOP reboot rule (`iop/sif.cpp`: DNAS310.IMG selects the
  asynchronous FILEIO server), e.g. `slice276-spec2-iop-runtime`. `android/native/CMakeLists.txt` verifies that file
  against the capsule pin and compiles it in place of the donor's `iop/sif.cpp`, exactly like the Windows build; a Spec II
  configure with a capsule that has no `sif.cpp` fails and names the file. Without it the game waits for ever on the
  `dev9x:` devctl after `INETCTL.IRX` and the picture stays black (TASK-180b).
- **Spec II sets `GT4_TARGET_SPEC2`** (TASK-180b). That definition selects the Spec II row of `native/game_target.hpp`, the
  guest addresses of every host hook (16:9 hold, 480p hold, display aspect, race camera, HUD canvas, license guard). The
  Android CMake now sets it for `GT4_TARGET=spec2` as the Windows build does; without it the Spec II library ran the
  v2.00 addresses, found no game-data object and stopped after the publisher screens.

- **Version:** `tauri.android.conf.json` sets the APK's `versionName` (`1.3.0-android-test1`) and `versionCode`. The
  launcher inside reports the PC version it is built from (`GT4_RELEASE_LABEL`), which also decides its update channel.
- **Signing:** `GT4_ANDROID_SIGNING` names a properties file with `storeFile`, `storePassword`, `keyAlias` and
  `keyPassword`. The owner's release key is in `private/android-signing/` of the main checkout (git-ignored). Without the
  variable the release APK is unsigned. Never commit the key or its password; every APK of the app must be signed with the
  same key, or Android refuses it as an update.
- **Symbols:** the full `libgt4.so` (with line tables) stays in the build folder and is copied beside each published APK
  (`symbols/`), so a tombstone from a phone can be symbolized with `llvm-symbolizer` by its Build ID.

## Logs (how Android is debugged)

| What | File in the app's data | logcat tag |
|---|---|---|
| Launcher (setup, disc pick, Play, updates, page) | `data/logs/latest.log` and the session logs | `GT4Recomp-launcher` |
| Shader prepare before Play (progress, attempts) | `data/logs/shaders.log` | `GT4Recomp-game` |
| Game (the same `[core2]`, `[perf]`, `[hw]`, `[dfp]` lines as on the PC) | `data/sessions/session-<time>/game.log` | `GT4Recomp-game` |
| How the game's process ended (exit status, crash, ANR, low memory) | `data/logs/game-exits/game-exits.log`; a native crash's tombstone as `.pb` and as text | `GT4Recomp-launcher` |

Over USB on a release (non-debuggable) build the same logs are mirrored into the app's external folder, readable
without root: `adb -s <serial> pull /sdcard/Android/data/io.github.moesuito.gt4recomp/files/` gives `logs/launcher.log`
(every launcher line) and `sessions/session-<time>/game.log` (each game session, written live). A `debug.env` pushed
there (`NAME=VALUE` lines, only `GT4_*` names are taken) adds variables to the next Play; each one is logged as
`debug.env: NAME=VALUE` in both logs.

Settings > About > Export logs saves one zip through the system's "save as" (latest.log, the newest launcher session
logs, the newest game logs, the game exits and crash texts, `settings.toml` and `system.txt` with the phone's model,
Android version, SoC, memory, display and refresh rate, Vulkan device and driver, and Vulkan features). Over USB:
`adb logcat -s GT4Recomp-launcher GT4Recomp-game`.

## The on-screen virtual pad (TASK-185)

Owner (2026-11-06): a first-hand controller for GT4 on a phone. It is drawn over the game picture only while no physical
controller is connected, and stops contributing input the moment one is.

| Piece | Where |
|---|---|
| The layout file the editor writes and the game reads | `<user>/virtual-pad.json` (`<user>` is the launcher's user folder, the one that holds `config/settings.toml`: `/data/data/<package>/user` on Android; the external `files/user` folder is tried too) |
| The built-in default, byte for byte the contract's JSON | `android/virtual-pad/default-layout.json`, packaged as the APK asset `assets/default-layout.json` (the Gradle `assets.srcDir` names that folder) |
| Setting and environment | `[controls] virtual_pad = "auto" \| "always" \| "off"` in `settings.toml` (default `auto`); the launcher passes `GT4_VIRTUAL_PAD` at Play (`gt4l_core::launch::virtual_pad_environment`) |
| Drawing and touch | `GameActivity`'s `VirtualPadView.kt`: outlined shapes, the PlayStation symbols on the face buttons, multi-touch, a stick that follows the thumb and recentres, light haptics when the layout asks for them |
| Layout model, maths and merge | `native/virtual_pad.hpp` / `.cpp` (pure C++), checked by the `native_virtual_pad` CTest fixture |
| The JNI seam | `native/window_sdl.cpp` (`nativeVirtualPadLoad/Geometry/FromPlayer/Binds/Touch/Active`) |

**The input path.** A touch on an element calls `nativeVirtualPadTouch(element, dx, dy, down)`; `gt4::vpad::Pad` turns the
element's `binds` into buttons at full pressure (255) and sticks into the two analog bytes, 128 at rest. At every guest
VBlank `on_vblank` merges that contribution into the state `ControllerInput` polled from the physical pad
(`gt4::vpad::merge`: buttons OR, a pressure takes the higher value, each stick axis takes the value further from rest) and
calls `ps2::set_pad_buttons/axis/pressure` once. The game reads port 1 and never learns which of the two produced a value;
an input recording keeps the merged state, so a replay drives what the player saw.

**The stick.** Its offset is measured from where the thumb landed inside the element, not from the centre, so a touch
slightly off-centre still starts at rest. The vector is clamped to the circle, a dead zone (`deadzone`, 0.08 by default,
per element allowed) is skipped and the travel from it to the edge scales to 0..127. The d-pad is read from the touch's
position relative to its centre (a third of the travel per direction, diagonals included).

**Visibility.** `auto` follows Android's input devices through `InputManager.InputDeviceListener` (`onInputDeviceAdded`,
`onInputDeviceRemoved`, `onInputDeviceChanged`) and the state at start; `always` ignores them; `off` never builds the
overlay. Every change is one line in logcat (`GT4Recomp-game`) and, through the native side, in the game log:
`virtual pad shown: no controller`, `virtual pad hidden: Xbox Wireless Controller connected`, `virtual pad shown: always
(GT4_VIRTUAL_PAD=always)`. A hidden pad releases everything it held, so no button can stay pressed behind a controller.

**Logs worth knowing.**
- `virtual pad mode: auto (GT4_VIRTUAL_PAD=auto)` — the mode of the session.
- `virtual pad layout: player layout: 12 elements, "GT4 default"` — which text was used; a broken file says
  `player layout is not usable (<reason>); the default is used`, an unknown `binds` or a clamped coordinate says so too.
- `[vpad] cross down`, `[vpad] lstick x=255 y=128`, `[vpad] lstick centred` — the states the game's pad took, written by
  the game thread at the VBlank where it applies the pad.

**Later: layouts per game context.** The layout model and the input mapping are deliberately separate. A later task adds a
context (menu, racing, replay) by choosing another `gt4::vpad::Layout` — `Pad::set_layout` takes one at any time, the
elements' `binds` are what the input path reads, and nothing in `on_vblank`, the merge or the JNI seam changes. The
activity would ask for the new geometry (`nativeVirtualPadGeometry`) and redraw; the file format keeps room for named
layouts (`version`, `name`).

**Evidence on the emulator (TASK-185, `build/evidence/t185/`).** The pad over the game picture with no controller, a held
Cross and a moved stick, the same session with a reported controller hiding it, a two-element player layout and the broken
file falling back to the default. The emulator renders through software Vulkan (`-gpu lavapipe`) and the host was shared
with other agents during the run, so the guest ran at about 0.4 VBlanks/s (the F8 report: `EE gs_drain ms/frame=2767`,
`[core2] draw=1111 ms`); the guest reaching an input-driven screen was not attempted for that reason. On the owner's phone
the same code path runs at the 60 VBlanks/s measured for TASK-180.
