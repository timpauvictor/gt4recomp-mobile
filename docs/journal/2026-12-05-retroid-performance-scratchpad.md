# Retroid performance scratchpad

Keep GT4-dev at 2× with hybrid shader fallback, exact simulation timing, and accurate readback for unsupported flare routes.

## Retroid optimization priorities

Ranked by likely player-visible impact on the current 2× configuration.
Only the existing measurements establish costs. The ordering below
uses those measurements where available and source-based judgment
for the remaining candidates.

| Rank | Optimization area | What would justify the first change |
| --- | --- | --- |
| 1 | **Motegi opening FIFO and renderer backlog** | The remaining 83 ms opening gap overlapped icon FIFO reads. The first 12 replies accumulated 56–59 ms before renderer service and 23–25 ms in download. First distinguish front/back queue drains, deferred draws and older GPU work. Try an earlier ordered copy or narrower provably independent flush before spending time on host copies. [FIFO cost split](#motegi-icon-dma-completion-and-cost-split) [Queue and conversion experiments](#readback-experiment-split-by-queue-and-gpu-work) |
| 2 | **Steady 2× scene rendering** | In the earlier over-budget 2× replay, scene work accounted for 95% of measured GPU time and feedback-only passes were the larger contributor among the two main pass groups. Recheck that on the current build with a warm 1×/2× diagnostic and a low-readback control. If GPU work scales with pixel count, rank feedback subdraws, fragment shaders and attachment copy/store traffic by actual time. If tiling or geometry dominates, examine vertex layout and expansion instead. Existing coalescing and palette options offer comparisons before new code. [Prior GPU stage timings](2026-11-29.md#retroid-vulkan-gpu-stage-timings) [Steady race comparisons](#configuration-first-comparisons-for-steady-racing) [Feedback subdraws](#feedback-draws-and-exact-subdraw-reduction) |
| 3 | **Remaining first-use Vulkan hitches** | Preparing the 36 Motegi pipelines already reduced the worst opening gap in the loading trial. Keep that control. Elsewhere, trace non-hybrid synchronous misses, worker waits, duplicate builds and driver-cache snapshots. Adjust the existing work queue's first-use priority before adding another worker. [Prewarm trial](#motegi-opening-hitch-attribution-and-prewarm-trial) [Driver cache contention](#driver-cache-contention-and-duplicate-shader-work) |
| 4 | **Other frequent exact visibility reads** | The already enabled light-only route improved warm Motegi pacing. Count how often remaining day, mixed and night routes wait on exact reads. Expand coverage only where cost is material and the consumer proof covers guest reads, packet output and long-session slot reuse. [Flare route boundaries](#where-the-existing-flare-route-can-expand) |
| 5 | **CPU throughput on ARM64** | Reprofile EE, VU and GS together on the current build. The VU0 macro helper's scalar ARM64 source path, VIF contiguous writes and the older GS strip/clear hotspots are concrete first checks. Use measured CPU time and dependencies to choose among them, texture decoding, GS descriptor/upload work and packet transport. Treat smaller dispatch, memory, VU lookup and hash-memo changes as follow-ups to profiling. [Android CPU audit](#source-audit-of-android-cpu-paths) [VIF unpacking](#vif-unpacking-and-packet-tails) |
| 6 | **Presentation and 480i menu work** | Compare readiness, latch and display before changing buffering. If merge/deinterlace work is significant, audit exact one-circuit presentation and preserve field history. If the image is ready on time, evaluate acquire/present latency and pacing instead. [Display composition](#display-only-passes-and-interlace-history) [Swapchain backpressure](#android-swapchain-backpressure) |
| 7 | **Transition and long-session costs** | Distinguish loading I/O from code faults, Vulkan pipeline work, target churn and durable save writes. Use known request boundaries for bounded read-ahead only if storage is on the critical path. Treat GPU spin and scheduling hints as diagnostics for measured wakeups or sustained clock drops. [Disc I/O](#disc-io-ahead-of-guest-completion) [Target allocation](#vulkan-target-allocation-and-pool-churn) |
| 8 | **Smaller or narrower CPU leads** | IOP decode and event housekeeping, guest/host audio, and live controller input are scoped experiments. Measure the right scenes, especially FMV/music-heavy menus and live fallback controller input. Keep the guest's timing, IRQs, audio and sampled inputs exact. [IOP attribution](#iop-instruction-and-event-attribution) [Audio](#audio-cpu-costs-without-changing-guest-audio-timing) [Controller](#live-controller-work-absent-from-replay) |

Use a same-input run with the current profile, paired by guest marker.
Record the resolved driver path and valid trace coverage. Keep
performance captures separate from image/FIFO hashing and periodic
ADB sampling. The earlier sampling control changed gap frequency
materially. Check the performance risk of tracing itself.
[Sampling overhead comparison](2026-11-29.md#retroid-timing-before-android-frame-handoff) 
An early measurement can reorder the unmeasured candidates.
[Timing coverage](#timing-attribution-and-comparison-coverage)
[Parity coverage](#match-parity-coverage-to-the-optimization)

### First Motegi comparison

Use the current 2× build and same-input opening with the existing
36-pipeline prewarm. Compare equivalent guest markers and keep the
exact FIFO setting. The following branches distinguish potential wins:

1. **Request-to-service dominates.** Use thread slices to see whether
   MTGS is running prior draws, runnable but unscheduled, or blocked.
   Join the FIFO request to the last source write and earlier submit
   fences before moving the copy. If earlier graphics work is required,
   only remove or reschedule work proven independent of the reply.
2. **The drain or overlap check dominates inside service.** Count work
   flushed by each drain and by the deferred-draw scheduler. Prove
   relevant GS blocks, channels and aliases before trying a smaller
   flush. A read of a texture handle can still depend on a different
   handle backed by the same GS memory.
3. **The conversion or fence wait dominates.** Compare the same
   nearest CT16 result using the existing render/transfer path as
   the control. Separate conversion GPU time from a fence on a busy
   submission, and count command-buffer reuse waits independently.
   A shorter conversion will not remove existing queue debt.
4. **The image is ready on time.** Follow its buffer through latch
   and present and check swapchain acquisition before tuning GS
   work as a display pacing fix.

The [current FIFO analyzer](../../android/tools/analyze_fifo_shader_waits.py#L66)
already identifies service, download flushes, forced submits and
nested phases. Retain missing/ambiguous joins as unknown. Nested
spans overlap and should not be added as independent savings.
Record a low-overhead paired timing run and a separate same-input
parity run with reply hashes, DMA completion order, frame hashes
and race-state coverage.
[Perfetto CPU scheduling](https://perfetto.dev/docs/data-sources/cpu-scheduling)

## Initial investigation order

1. **Measure the flare cutoff.** Astra and Opus both put this first. Capture a full warm Motegi West B-Spec race with the Mustang and the installed build. Find the last tagged generation, compare presentation gaps over 20 ms and Vulkan readback time on both sides, and record shader misses and Android thermal status. If the 4,096-read transition is visible, test safe atlas slot reuse after the last draw has consumed the slot. A matched control should move or remove the cutoff. Recheck composed frames, unrelated FIFO replies, and race-state identity.
2. **Explain the five opening shader misses.** Opus ranked this next. Separate shaderc, driver pipeline creation, fallback promotion, and the stall observed by presentation. Prewarm the expensive track-specific pipeline variants during loading when the evidence supports it. Record both load time and the worst opening gap. The measured 100–117 ms hitches are the biggest remaining individual stalls.
3. **Find one larger steady GPU win.** Compare Opus’s render-pass split and framebuffer-copy idea against Astra’s proposal to run one proven intermediate effect at native resolution while keeping the track, cars, and HUD at 2×. Start with a warm track that still drops frames. Rank candidates by measured per-pass cost. Preserve shared depth, aliasing and FIFO semantics, and check night and camera changes.
4. **Reprofile the CPU and remaining exact reads.** Astra highlighted triangle-strip decoding and vertex expansion in the older profile. Measure it on the installed build before changing it. Opus suggested extending deferred, ordered readbacks to more eligible consumers if exact reads still explain late frames. Check sun readbacks and low-readback controls before taking on a wider queue redesign.

Previous controls found no repeatable live pacing gain from deferred clears and failed fidelity checks for broad draw omissions. The initial cutoff run uses the current limit to establish whether a measurable regression occurs before changing it.

## First cutoff measurement

The installed GT4-dev build reached ordered generation 4,096 at
118.875 seconds after Motegi's racing camera marker. Android thermal
status was zero before and after. The race ended before a full
19-second post-cutoff window, so the comparison uses two 13-second
windows with one second excluded on each side of the transition.

| Window | Gaps over 20 ms | Worst gap | Vulkan readback wall time | Shader misses |
| --- | ---: | ---: | ---: | ---: |
| Before | 9 | 33.328 ms | 26.907 ms | 1 |
| After | 19 | 33.328 ms | 883.995 ms | 0 |

All three largest post-cutoff gaps overlapped a 128-qword FIFO read.
This single race establishes that the GPU route stopped and readback
waits returned. Race position and camera may contribute to the gap
difference. A moved-cutoff control should test how much the cutoff
itself explains. The harness restored and verified the play profile.
Raw evidence and the matched-window report are under ignored
`private/flare-build-recovery/play-flare-cutoff/gpu-installed/`.

## Moved-cutoff control

Both arms used the same ARM64 Release APK, 2× Motegi West B-Spec,
the Mustang and cloned caches with hybrid fallback. The test-only
`GT4_FLARE_MEASUREMENT_LIMIT` override applies only to the extended
ordered trial. The installed play profile still uses 4,096. The
higher arm retried after an Android notification obscured the title.
The two successful races followed the same menu sequence, with no
deterministic guest input replay.

Five-second windows leave half a second on either side of each marker.
Each covered 4.982 seconds of presented frames. Android thermal status
was zero before and after both runs.

| Trial limit | Marker | Race seconds | Readback wall time before → after | Gaps over 20 ms before → after |
| --- | --- | ---: | ---: | ---: |
| 4,096 | 4,096 | 116.962 | 0 → 205.659 ms | 4 → 2 |
| 4,352 | 4,096 | 118.670 | 0 → 0 ms | 1 → 2 |
| 4,352 | 4,352 | 126.051 | 0 → 313.221 ms | 1 → 9 |

The heavy readback waits moved with the cutoff. Gap counts did not
move consistently across both runs. Both caps ended on GPU-owned
replies and the measured windows had no atlas misses. The runner
restored and verified the user's APK and debug profile. The comparison
is in ignored `private/flare-build-recovery/moved-flare-cutoff/comparison.json`.
The candidate APK SHA-256 is
`a147a20925c63467b6b09ed8424f6d23dc41621d4e099f92682a216a345e996f`.

The atlas already has eight rolling rows. GS packet lookup checks
the full generation while the shader indexes the row using three
generation bits. A longer-lived implementation can retain full
generation identity on the CPU and encode the physical row at the
vertex boundary, subject to verifying ordering between the last
draw sampling a row and the next write to it.

## Full-session atlas reuse

The full-session play setting keeps the existing route and renderer
checks while removing the diagnostic 4,096-read cutoff. The GS cache
retains the full generation. After lookup, vertex metadata carries
only the pixel and the physical row of the eight-row atlas. Before
a qualified full-session read can replace a row, the GS queues any
buffered draws and drains its CPU back queue. The Vulkan image barrier
orders any earlier vertex sampling before the new row write. The
producer falls back to ordinary FIFO at the protocol's 32-bit limit
instead of wrapping through reserved generation zero.

The 2× warm Motegi full race reached ordered generation 4,920, with
541 GPU-owned replies after generation 4,096 and no atlas misses.
In two ten-second windows around the former cutoff, Vulkan readback
wall time stayed at zero. Gaps over 20 ms went from six to two and
the worst gap held at 33.326 ms. This was one live race with Android
thermal status zero before and after. Evidence is in ignored
`private/flare-build-recovery/full-session-flare/full-session/`.

A same-input replay seeded the wire generation near 16,384.
The GPU arm accepted 1,710 GPU-owned replies, including 1,695
at or above that former renderer ceiling, and returned 1,102
exact ordered replies. It reached GPU generation 19,180 with
zero atlas lookup misses. All 124 composed frame hashes and
1,905 race-state samples matched the new accurate control.
Both stopped at 9,127 guest frames and 44,861,463,650 EE cycles.
The sampled dynamics bytes matched. Differences in the race
snapshot were confined to the substituted visibility table.
Evidence is in ignored
`private/flare-build-recovery/full-session-parity/`.

The normal APK, without the isolated-card replay overlay, was
installed as GT4-dev with `GT4_FLARE_FULL_SESSION=1`. The
existing 2× malisx2 settings and hybrid fallback were verified
over ADB along with the APK, shader and installed profile. The
APK SHA-256 is
`b08604bd8ffc52ecfef0e1b9a4efdff6756b340d02f1db2430dba9d983bbfa2e`.

## Motegi opening hitch attribution and prewarm trial

Two 2× Motegi West starts with full-session flares, hybrid fallback,
and cloned caches logged five SPIR-V misses in the first 12 seconds.
None overlapped the worst gap. The 99.970 ms and 116.626 ms gaps
overlapped respectively 36 and 39 synchronous non-hybrid TFX
pipeline creates, with 54.80 and 64.75 ms inside Vulkan graphics
pipeline creation. A 512-qword FIFO read also overlapped each gap
and took 13.920 and 14.987 ms end to end. Its Vulkan download was
6.848 and 7.918 ms. These spans are timing evidence and may overlap.

The private same-APK experiment prebuilt the 36 selectors common
to the two traces. The harness requested them after confirming race
options, while the track was loading. Each treatment built all 36
and took 59.008 or 60.399 ms. The test measured loading from confirming
the options to the first verified grid view.

| Arm | Worst opening gap | Gaps over 20 ms | SPIR-V misses | Options to grid |
| --- | ---: | ---: | ---: | ---: |
| Control | 99.973 ms | 13 | 5 | 6.111 s |
| Prewarm A | 66.642 ms | 15 | 5 | 5.397 s |
| Prewarm B | 66.647 ms | 14 | 5 | 6.122 s |

The worst gap fell by two refresh intervals in both treatments.
Total late gaps did not improve. The load measurements varied
between runs and cannot resolve the cost of a roughly 60 ms task.
The 512-qword FIFO read still overlapped the worst gap after prewarm.
The separate 256/768-qword cluster also still overlapped a gap near
67 ms. Android thermal status was zero before and after each arm.
The harness restored and verified the user's play APK and profile.

The trace build SHA-256 was
`1a612343da8ca43b93d8ae0f2f493b003bae3da5568696cab4170014f41e438b`.
The private treatment APK SHA-256 was
`20850d3c08db62c158dd2051ad7018ed8c478039973c4e3f7fa7d777cf7f4145`.
Evidence, the selector list and runner are under ignored
`private/retroid-evidence/bspec-research/motegi-opening-{pipeline,prewarm}/`.
The checked-in change adds opt-in timing and analysis. The private
prototype has no automatic track selection or cross-track parity
coverage and is separate from the installed play build.

## Automatic prewarm in the play build

At the owner's request, enabled the 36-pipeline Motegi set in
GT4-dev. The Android opt-in prepares the exact selectors when the
NTSC-U game identity is set at startup on the Mali-G77, with 2×
and hybrid fallback enabled. Startup makes the set available without
the private harness's track-loading signal. The setting is off by
default elsewhere.

The automatic build prepared all 36 variants in 100.604 ms at
startup. In its 2× Motegi run, the 512-qword-associated gap was
49.984 ms. The worst gap was an 83.301 ms interval overlapping
the 256/768-qword FIFO burst. There were 18 gaps over 20 ms
and five SPIR-V misses in the first 12 seconds. This single
automatic-build run does not show a lower total late-gap count.

The next target is the remaining FIFO burst. Its observed
local-to-host sources include 64×32 and 96×64 PSMCT16 regions.
The 512-qword read is a separate 64×64 PSMCT16 transfer.
Identify what consumes these bytes and how soon, then test an
earlier GPU copy at an ordered point while preserving exact
FIFO replies. Keep these transfers separate from flare visibility.

Installed and verified APK SHA-256
`362294d78ffe8428ea292d53bc0361569f64db3d0c7bf4cdc848459630eb82d1`
with 2×, hybrid fallback and full-session GPU flares intact.
Evidence is in ignored
`private/retroid-evidence/bspec-research/motegi-opening-play/`.

## Motegi FIFO producers and early-copy timing

The ARM64 diagnostic joined all 26 selected guest DMA reads to
their generated EE producer, the matching GS descriptor and the
renderer FIFO reply. These are PSMCT16 transfers. GS format value
2 was incorrectly called PSMCT24 in the initial prewarm note.

| Qwords | Transfers | Pinned wrapper return | Content | Longest renderer FIFO wait |
| --- | ---: | --- | --- | ---: |
| 256 | 12 | 0x00393c60 | 64×32 car icon | 4.671 ms |
| 768 | 12 | 0x00393c08 | 96×64 car icon | 26.694 ms |
| 512 | 2 | 0x00330c68 | 64×64 screen thumbnail | 48.044 ms |

The guest-buffer and source descriptor matches confirm the
producers. Static code identifies the icon rendering routine
and thumbnail downsample routine. This trace stops at the exact
DMA reply and does not measure the first subsequent access to
the buffer. The icon bytes feed the HUD path. A named live trace
of each first EE/VIF/GIF consumer is still needed before moving
reply completion later.

The renderer saw each TRXDIR command after the guest had started
the synchronous DMA call. The hardware GS processed TRXDIR just
8–51 µs before FIFO service began. The renderer queue's setup
timestamp was 1–79 µs before the FIFO call across the three sizes.
The EE builds the descriptor earlier, at median leads of roughly
38–56 ms across these groups, but that is guest list construction
before the queued draws execute. It is not a ready source image.

The trace counted 34 forced Vulkan download submissions across
these 26 transfers. The immediate setup hook offers too little
lead to hide the observed waits. The next experiment is to trace
first use and see whether the 12 icon reads per burst can share
submissions without changing their exact bytes or order. Keep the
separate thumbnail path exact while investigating its producer
draws and queue wait.

The 2× Motegi run kept full-session flares, startup prewarm and
hybrid fallback. The runner restored and verified the play APK
and profile. Diagnostic APK SHA-256
`87200847a79fb0c3bed0cfc44973bd05411e62b04f3fd2d94786e754270f29c3`.
Raw log and `provenance.json` are in ignored
`private/retroid-evidence/bspec-research/motegi-fifo-lead/opening-a/`.

### Motegi first direct DMA use

Two 24-second Mustang B-Spec runs at 2× used the same diagnostic
APK, startup prewarm, hybrid shader fallback and full-session
GPU flares. The first retained Live View (run-fwhizk9v). The second
opened Race Monitor seven seconds after the race view appeared
(run-fb0p0_9u). The final screenshot shows all six side-view icons
and the selected Mustang's larger image.

Confirmed. Both runs recorded two bursts of 12 icon replies.
The second burst replaced the first burst's watched buffers
without an observed direct DMA read. Live View had no matching
direct DMA reads during the capture. Race Monitor uploaded all
six 64×32 buffers and one 96×64 buffer through GIF DMA, with
full buffer coverage and bytes identical to the FIFO replies.
The first of the seven uploads started 10.478 seconds after the
last reply in the second burst. Individual reply-to-upload gaps
were 10.478–10.555 seconds. No thumbnail upload matched.

The probe watches the first overlapping outbound DMA source.
It cannot observe ordinary EE loads or copies through another
buffer. The gap establishes when these exact bytes reached GIF
DMA in this run. Safe deferral requires establishing whether
the EE consumes each destination or depends on DMA completion
before then. The experiment changed no FIFO completion behavior
and measured no batching speedup.

The runner restored and verified the play APK and profile.
Diagnostic APK SHA-256
`fe49b7e18b67113ceaa152637da1458a260e6853eeff0471d0ab4e13c197a074`.
Logs, summaries and screenshots are under ignored
`private/retroid-evidence/bspec-research/motegi-fifo-first-use/`
in `default-view/` and `opening-b/`.

### Motegi icon DMA completion and cost split

Confirmed by static inspection of the pinned v2.00 translation.
`CarIconMaker::render` reads the destination pointers at
`0x00393BF0` and `0x00393C48`. Its wrapper passes each pointer
to the display-list builder at `0x004A5178`, which writes the
reverse DMA descriptor and trailer. Reading the pointers at
these sites gives no evidence of earlier reads of the pixels.

The guest handler at `0x004AB930` switches VIF1 and the GS bus
to receive, loads the descriptor's address and size into D1
MADR and QWC, and starts reverse DMA at D1 CHCR. The runtime
`run_normal(1)` waits for `gs::read_image` before clearing
CHCR.STR and raising D1 completion. The guest completion path
at `0x004AB9C0` can invoke a descriptor callback, restores
BUSDIR and VIF1 direction, then starts the forward VIF1 and
GIF chains. The audited handler is in `unit_00EA.cpp`,
SHA-256 `6a5a927541b230584719b8d73c67bfc37f15b7c7ede9d11c152855a43dd1d3aa`.
The reverse transfer and its interrupt therefore sit on the
render chain's critical path even when the upload is deferred.
Whether any callback or other EE path reads the pixel range
before GIF DMA remains unknown.

The renderer telemetry already captured for the first-use
experiment breaks down as follows. These are sums across 12
icon replies per burst, excluding thumbnails. The queue and
download phases are parts of FIFO wall time.

| View | Burst | FIFO wall time | Queue to service | Download phase | Forced submissions |
| --- | --- | ---: | ---: | ---: | ---: |
| Live View | First | 85.18 ms | 55.96 ms | 24.82 ms | 16 |
| Live View | Second | 33.16 ms | 10.44 ms | 20.72 ms | 16 |
| Race Monitor run | First | 86.33 ms | 59.37 ms | 22.97 ms | 16 |
| Race Monitor run | Second | 45.55 ms | 22.57 ms | 20.75 ms | 16 |

These are instrumented runs at 2×. The first burst predates
the view switch in both runs. Roughly two thirds of its FIFO
wall time was already spent waiting to enter renderer service.
Optimizing only the measured download phase could recover at
most 23–25 ms of that first burst at the measured queue time.
The second burst leaves more room for download improvements
as a fraction of its cost.

For a completion-preserving experiment, keep the current
guest interrupt and descriptor order and capture each source
at its original GS command position. Measure the render work
ahead of the reply separately from the final copy. An early
acknowledgment experiment would additionally need a trace of
the first EE loads through the direct and aliased RAM paths,
coverage of other DMA readers, and a check that all relevant
completion callbacks see the expected bytes. The static
audit alone does not establish those conditions.

## Amortization and Vulkan research (2026-12-07)

These are experiment ideas for the Retroid Mali-G77 at 2×. Device
support and performance for the proposed Vulkan paths are unknown.
The installed build already prepares the 36 measured Motegi selectors
at boot and keeps the qualified flare route on the GPU. Start by
measuring the remaining icon FIFO burst.

### Advance or eliminate exact readback work

1. **Trace the queue before moving work.** The first 12 icon replies
   accumulated 56–59 ms queued and 23–25 ms in the download phase.
   Join a transfer ID across the guest descriptor, GS source writes,
   FIFO service, pass end, submit, GPU timestamps where available,
   host wait, byte copy and DMA interrupt. Add Android Perfetto
   FrameTimeline and scheduler slices to distinguish late rendering
   from thread scheduling and compositor delay. Determine whether
   the time before service is actionable CPU backlog, waiting for
   ordered graphics work, or another dependency.
   Read GPU timestamps after availability so profiling adds no wait.
   Use calibrated timestamps for host/GPU correlation if supported.
   [Perfetto FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline)
   [Khronos timestamp queries](https://docs.vulkan.org/samples/latest/samples/api/timestamp_queries/README.html)
2. **Start the copy at the producer.** The observed TRXDIR-to-service
   window was only 8–51 µs. Look for a point after the last relevant
   producer write but before TRXDIR where the source rectangle and
   format are already known. Preserve the snapshot at the original
   GS command position, including aliased GS memory writes. On a
   miss or intervening write, take the exact current path. Use a
   single ordered queue first. Measure whether the copy overlaps
   useful work and whether advancing submission adds render-pass
   breaks or extra submits. Signal DMA completion in its original
   order after the exact bytes are visible in guest RAM.
   [Vulkan copy commands](https://docs.vulkan.org/spec/latest/chapters/copies.html)
3. **Reuse staging and isolate the wait.** Measure a persistently
   mapped ring of bounded readback slots, with per-slot completion
   and reuse only after GPU and host consumption. Compare compatible
   host-cached memory types, accounting for non-coherent alignment
   and invalidation. Time cache invalidation and CPU repacking
   separately. Try converting and packing only the requested native
   CT16 rectangle on the GPU if the trace shows costly CPU packing
   or excess bytes. Preserve exact color conversion, coordinate
   selection and GS layout. Batch copies only when all sources are
   ready and there is no earlier guest completion waiting on them.
   [Vulkan host visibility](https://docs.vulkan.org/spec/latest/chapters/memory.html)
4. **Reduce disruption to Mali render passes.** Count pass breaks,
   stores/reloads and forced submissions per reply. Where ordering
   permits, schedule a copy at a pass boundary that already exists.
   Check whether barriers cover unrelated resources or stages and
   narrow them only after identifying the producer and consumer.
   Try a second queue only as a measured follow-up. Mali can share
   hardware between compute and vertex work, so extra queues alone
   do not establish overlap.
   [Arm Mali synchronization](https://developer.arm.com/community/arm-community-blogs/b/mobile-graphics-and-gaming-blog/posts/vulkan-synchronization-how-pipeline-barriers-map-to-mali-gpu-hardware)
   [Khronos tile-based rendering guide](https://docs.vulkan.org/guide/latest/tile_based_rendering_best_practices.html)
   [Khronos async compute sample](https://github.khronos.org/Vulkan-Site/samples/latest/samples/performance/async_compute/README.html)
5. **Test reuse before considering deferred guest delivery.** Check
   whether identical reads recur with unchanged GS source versions.
   An exact cache would need to cover the format, rectangle, source
   layout and every contributing GS write, including aliasing. The
   observed 10.5-second delay to seven direct GIF uploads is a lead
   for later reuse. Deferring guest bytes or acknowledging early
   would require tracing EE loads, callbacks and other DMA readers.
   Keep that outside the first experiment.

### Spread pipeline creation across loading frames

1. **Budget new variants by expected first use.** Carry forward the
   current boot prewarm as the control. Use captured selector order
   and trustworthy track/loading markers to schedule high-priority
   variants across menu or loading frames. Stop dispatching more
   work when time runs low. A budget cannot preempt a compile
   already in progress. Measure a single background worker against
   render-thread scheduling, including cache lock contention and
   CPU contention. Use the existing hybrid fallback only for states
   where its output has been qualified. Record misses at first use,
   startup duration, loading duration and opening gaps.
   [Epic PSO precaching](https://dev.epicgames.com/documentation/en-us/unreal-engine/pso-precaching-for-unreal-engine)
2. **Reuse across launches and contain cache misses.** Measure cold,
   warm and cloned-cache runs before changing cache policy. Query
   pipeline creation feedback where supported to help attribute
   cache hits and stage durations. If the device enables
   pipelineCreationCacheControl, try fail-on-compile-required on
   frame-critical creates and route misses to preparation when a
   qualified fallback exists. Validate cache compatibility by
   device, driver and pipeline inputs. Test pipeline binaries or
   graphics pipeline libraries only after confirming device support
   and a remaining creation cost. Separately count whether supported
   dynamic state could reduce the selector set without altering draw
   behavior.
   [Khronos pipeline creation feedback](https://docs.vulkan.org/refpages/latest/refpages/source/VK_EXT_pipeline_creation_feedback.html)
   [Khronos pipeline cache guide](https://docs.vulkan.org/guide/latest/pipeline_cache.html)
   [Khronos cache control](https://docs.vulkan.org/refpages/latest/refpages/source/VK_EXT_pipeline_creation_cache_control.html)
   [Khronos pipeline binary sample](https://docs.vulkan.org/samples/latest/samples/extensions/pipeline_binary/README.html)
   [Khronos Vulkan samples](https://docs.vulkan.org/samples/latest/samples/README.html)

### Compare on hardware

Use the same-input Motegi 2× control with full-session flares and the
existing startup prewarm. Change one variable per candidate. Record
worst and p95/p99 opening intervals, counts over 20 ms, queue and
download times, forced submissions, loading time, thermal status
and any gain or loss in steady pacing. Verify complete FIFO reply
hashes, DMA completion order, composed frames and race state.
Repeat with a low-readback control and add camera changes before
generalizing. If the trace rules out useful copy overlap, prioritize
reducing the ordered renderer work ahead of service.

## Broader optimization research (2026-12-07)

These experiments target steady frame cost as well as outliers. The
priority is to identify which hardware or thread runs out of time in
a warm race on the current build. Keep the measured Motegi opening
as a separate workload.

| Lead | First experiment and decision |
| --- | --- |
| Classify GPU limits | Profile the same warm scene at 1× and 2× with equal guest input, camera and cache state. Measure GPU pass time, CPU running and waiting time, and present intervals. If supported, sample Mali fragment, tiler, external-memory traffic and early/late depth counters. A scale-dependent result narrows the search. Use the counters and timings to distinguish pixel execution from bandwidth or synchronization. [Arm Performance Studio](https://developer.arm.com/community/arm-community-blogs/b/mobile-graphics-and-gaming-blog/posts/finding-and-fixing-hidden-performance-problems-in-mobile-games-with-arm-performance-studio) |
| Reduce fragment work | Rank expensive draws by measured GPU cost. Run their actual shader variants through Mali Offline Compiler targeting G77. Look for register spilling, texture cost and paths that disable early depth rejection. Trial one exact shader simplification or specialization for a common state. Check GS alpha fail and depth writes, blending, feedback and FIFO before enabling it. Consider one native-resolution intermediate only if its sampling and downstream effects qualify independently. Retain the earlier broad draw-omission failures as a control. [Arm Mali Offline Compiler](https://developer.arm.com/Tools%20and%20Software/Mali%20Offline%20Compiler) |
| Cut framebuffer bandwidth | Audit redundant transitions through undefined layouts, repeated attachment stores and reloads, and full-target copies. For an eligible frequently reused color target, compare preserving the known layout to the current path and measure tile write elimination and external write traffic. For feedback copies, test a tighter copy region only after accounting for filtering, aliasing and later views of the same GS memory. [Khronos layout transitions sample](https://docs.vulkan.org/samples/latest/samples/performance/layout_transitions/README.html) |
| Reduce GS CPU and driver work | Resample the GS thread on the installed configuration. The older warm profile had 212 samples in the packed triangle-strip kernel, 196 in local-memory clears, 173 in Draw and 110 in the 32-bit block writer out of 2,458 GS samples. Check which still matters. For a hot strip or block-write kernel, use LLVM vectorization remarks and compare compiler-generated code with a narrow exact NEON path including short strips, degenerate vertices, unaligned tails and format masks. For hot Draw setup, count redundant descriptor writes and transient buffer allocations before trying descriptor reuse or a fenced per-frame upload arena. [Android Simpleperf](https://developer.android.com/ndk/guides/simpleperf) [LLVM vectorization diagnostics](https://llvm.org/docs/Vectorizers.html#diagnostics) [Arm NEON on Android](https://developer.arm.com/Additional%20Resources/Video%20Tutorials/Getting%20Started%20with%20Neon%20Intrinsics%20on%20Android) [Khronos descriptor management sample](https://docs.vulkan.org/samples/latest/samples/performance/descriptor_management/README.html) |
| Reduce EE/VU CPU cost | Sample EE, VU and GS together. Compare on-CPU work and wait durations, and collect branch, cache and TLB counters only if the device exposes them. If EE dispatch is prominent, try direct host branches for proven hot successors with identical guest event and budget exits and a generic path for remaining targets. If instruction footprint is dominant, try selective inlining or hot/cold layout. When preparing a published build, evaluate separate Android PGO profiles trained across menus, race starts and steady racing, with a held-out scene. [AOSP Simpleperf counters](https://android.googlesource.com/platform/system/extras/+/refs/heads/main/simpleperf/doc/executable_commands_reference.md) [Clang PGO](https://clang.llvm.org/docs/UsersManual.html#profile-guided-optimization) |
| Improve presentation and sustained speed | If frames are ready on time but late at display, inspect compositor timing, swapchain queue depth and input latency before an opt-in pacing comparison. Test Swappy only after identifying a display-side issue. For long races, correlate clocks and thermal headroom with frame intervals. Inspect runnable delays and core migrations before changing CPU scheduling. Test an Android performance hint session only if trace evidence implicates CPU ramp-up or scheduling. Keep simulation clocks and input delivery fixed in both experiments. [Perfetto CPU scheduling](https://perfetto.dev/docs/data-sources/cpu-scheduling) [Android Frame Pacing](https://developer.android.com/games/sdk/frame-pacing/) [Android ADPF](https://developer.android.com/games/optimize/adpf/best-practices-adpf) |

Start with the warm 1×/2× comparison and a fresh GS/EE/VU profile.
Use a repeatable low-readback race window for steady work, plus
Motegi opening and a night or replay scene for coverage. Compare
alternating arms and report CPU/GPU work and display intervals
independently. Use exact FIFO replies, composed frames and sampled
race state as gates for candidates intended to preserve output.
A diagnostic change in scale helps identify a bottleneck. It does
not establish that the lower scale belongs in the play profile.

## Geometry, textures and memory follow-up

These are separate from prewarming and FIFO scheduling. For each lead,
first count how often it occurs in the current renderer. Where possible,
use the existing same-input GS replay for byte and frame comparisons,
then repeat on-device to check timing. A single Android GPU Inspector
frame can identify the draws, vertex layouts and textures behind a
costly pass if capture works on the installed driver. Keep capture-run
timings separate from the uninstrumented live comparison.
[Android GPU Inspector frame profiler](https://developer.android.com/agi/frame-trace/frame-profiler)

- **Reduce geometry traffic.** Count uploaded vertex and index bytes
  after strip expansion, and compare them with tiler time. If the
  position-only binning pass fetches interleaved attributes, test
  splitting position from the other attributes. Include the extra CPU
  packing cost. If duplicated vertices or wide indices are substantial,
  test indexed reuse or 16-bit indices with a per-batch base vertex.
  Preserve primitive order, strip parity, degenerate handling and
  provoking vertices for flat shading.
  [Android vertex format analysis](https://developer.android.com/agi/frame-trace/vertex-formats)
  [Khronos indexed draw batching sample](https://docs.vulkan.org/samples/latest/samples/performance/multi_draw_indirect/README.html)
- **Narrow exact shader interfaces.** Inspect vertex outputs and fragment
  inputs for unused components and for fields whose bit width can be
  proven sufficient through interpolation. Try one interface change
  where the device exposes the required feature. Texel coordinates,
  perspective division, depth and alpha thresholds need boundary
  cases. An integer value fitting in 16 bits at the vertex alone
  does not prove that interpolating at lower precision is safe.
  [Khronos 16-bit shader interface sample](https://docs.vulkan.org/samples/latest/samples/performance/16bit_storage_input_output/README.html)
- **Keep compatible draws together.** Count adjacent draws with matching
  pipeline, attachments, blend/depth state and resource bindings.
  Measure CPU command recording for those runs before trying packed
  multi-draw on a supported device. Leave feedback, framebuffer
  masks, barriers and guest-visible operations at their ordered
  boundaries. Preserve per-draw values and check GPU time as well
  as CPU time, since indirect argument fetches and extra packing
  also cost work.
  [Khronos multi-draw indirect sample](https://docs.vulkan.org/samples/latest/samples/performance/multi_draw_indirect/README.html)
- **Compare palette lookup with expanded textures.** Attribute decode,
  upload and sampling cost to a specific hot indexed format. Compare
  retaining a compact index image plus an exact palette lookup with
  expanding and reusing a cached RGBA image. For filtered draws the
  palette lookup must produce colors before blending the taps.
  Cover CLUT reloads, alpha expansion, mip and wrap behavior, and
  aliased GS memory writes. The tradeoff is fewer bytes versus
  additional texture requests and address calculations.
  [Arm texture pipeline and bandwidth analysis](https://developer.arm.com/community/arm-community-blogs/b/mobile-graphics-and-gaming-blog/posts/accelerating-mali-gpu-analysis-using-arm-mobile-studio)
- **Find cache churn before changing eviction.** Count texture cache
  rebuilds by cause, bytes reuploaded, resource lifetimes and allocation
  peaks across race, replay and menu transitions. Replay a cycle that
  reuses the same textures. If the renderer repeatedly evicts and
  rebuilds unchanged entries, try retaining the proven reusable
  entries within a bounded memory budget. If writes invalidate large
  entries for tiny updates, first prove which GS blocks and palette
  state each entry depends on before testing narrower invalidation.
  Track peak memory and reclaim across repeated races as well as
  elapsed time.
  [Android GPU Inspector resource inspection](https://developer.android.com/agi/frame-trace/frame-profiler)

Among these, first check the existing captures for vertex/index bytes
and texture decode/reupload bytes. Those two counts decide whether
geometry representation or texture reuse merits an isolated prototype.

## Source audit of Android CPU paths

This pass compares repository code with platform and compiler sources.
The findings below describe the code. Savings, frequency of execution
on the play build, and device-tool support are still unmeasured.

### Start with the ARM64 scalar fallback

- The Android CMake build uses the fast headers generated by
  [prepare_fast_headers.py](../../scripts/prepare_fast_headers.py).
  The selected VU0 macro operations call `ps2::fp4`, but
  [fp4.hpp](../../native/fp4.hpp) only has an SSE4.1 specialization.
  Its ARM64 source path calls scalar exact soft-float for each lane.
  Clang may already combine some of those operations, so inspect
  the generated AArch64 first. If samples confirm a hot path,
  compare a NEON integer implementation of one operation at a time.
  Leading-zero count, lane shifts and widening multiplication
  map directly to NEON instructions. Keep the exact donor rounding,
  overflow, underflow, masked write and signed-zero behavior.
  Use the existing [operation fixture](../../native/vu_fast_ops_fixture.cpp)
  and add mixed lanes and partial destination masks wherever needed.
  [Arm Advanced SIMD intrinsics reference](https://arm-software.github.io/acle/neon_intrinsics/advsimd.html)
- The current Android configure recipe requests `-O2` in Release, and
  [CMake](../../android/native/CMakeLists.txt) pins the floating-point
  contraction and aliasing assumptions. Compare optimization remarks
  before piloting a per-target `-O3` experiment on a measured hot loop
  or source unit. More inlining can increase instruction footprint,
  so compare text size, CPU cycles and available instruction-cache
  counters. Keep the pinned numerical options. Profile-guided build
  experiments remain for publication under the release rule.
  [Clang optimization levels](https://clang.llvm.org/docs/CommandGuide/clang.html)
- [ipu_fast.hpp](../../native/ipu_fast.hpp) already handles the DC-only
  IDCT case and skips zero coefficients while preserving accumulation
  order. For a menu/video-only profile, inspect the color conversion
  loop for redundant chroma expansion, temporary rows and scalar
  tails before considering explicit NEON. The fixture's existing
  RGB16/RGB32 and alpha-threshold comparisons are a baseline.
  Track menu presentation separately from steady races.

### Separate AOT lookup from execution

[aot_find_program](../../scripts/vu1_aot_overlay.inc) caches a result,
including a miss, by entry address and code generation. On a
generation miss it checks image status use, walks reachable PCs,
computes a key, searches generated entries, then checks the identity
digest before accepting the result. A hot generation hit is one slot
lookup, so start by counting misses, scan time, reachable-set size and
registry hits before changing it. If the same generation resolves many
different entries, cache the image-wide status scan by generation.
If the registry search matters, index by key and entry while retaining
digest and flag checks. Measure each independently. The generated
functions already localize VI state, shadow normalized vectors, and
avoid flag work when it cannot be observed. Further register-state
localization must cover every budget exit, interpreter handoff and GIF
kick. Use [the emitter](../../tools/vu_recomp/src/vurecomp.cpp) and
[the AOT contract](../../tools/vu_recomp/src/vu_recomp_contract.hpp)
to identify those boundaries.

### Measure the host overhead separately

- [The Android cluster sampler](../../native/android_diagnostics.cpp)
  starts from SDL window initialization and polls thread `/proc` state
  every 16 ms, including when the HUD flag is absent. The field is the
  last CPU used, so this is placement sampling rather than scheduled
  CPU time. For a clean comparison, test whether sampling only during
  HUD or F7/F8 intervals reduces wakeups. Preserve both diagnostics.
  Use scheduler slices for actual scheduled time and runnable delay.
  [Perfetto scheduling](https://perfetto.dev/docs/data-sources/cpu-scheduling)
- [The POSIX frame clock](../../native/frame_clock_posix.cpp) sleeps to
  an absolute deadline and can spin for the final 500 µs. At 60 paced
  releases per second the theoretical spin ceiling from that window is
  about 30 ms of runnable CPU per second. Check actual spin and timer
  wake lateness before comparing a shorter window or sleep-only
  experiment. Compare delivered frames, EE deadlines, audio
  underruns and thermal behavior while preserving the guest clock.
- [The SDL audio host](../../native/audio_sdl.cpp) pumps its bounded
  queue at guest VBlank in [window_sdl.cpp](../../native/window_sdl.cpp).
  Attribute queue and stream-call time before pursuing a pull callback.
  Use the existing audio-off option only as a short diagnostic and
  account for pacing differences. A callback experiment would have
  to preserve SPU samples and rate control, with blocking or allocating
  work kept outside the callback.
  [Android low-latency audio guidance](https://developer.android.com/games/sdk/oboe/low-latency-audio)
- [The Android disc adapter](../../native/android_main.cpp) services
  offset-based reads with `pread`. Measure read sizes, locality and
  guest completion wait before trying bounded read-ahead for a proven
  sequential loading burst. Preserve exact bytes, short-read behavior
  and DMA completion order. Check descriptor support first because
  Android document providers have several ways to supply data.
  [Android ContentResolver](https://developer.android.com/reference/android/content/ContentResolver)
  [POSIX file access advice](https://pubs.opengroup.org/onlinepubs/9699919799/functions/posix_fadvise.html)

### Android transport and existing renderer paths

The code check changes where several earlier experiments should start.

| Path | What the code already does | Next question |
| --- | --- | --- |
| Pipeline preparation | [GSDeviceVK.cpp](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L9025) records first-use selectors across sessions and already has a bounded background precompile queue with up to four workers. The GS steals a still-queued job and can wait if a worker is compiling it. The hybrid fallback has a separate worker and a restricted selector family. | Compare the existing worker policy with one prioritized worker. Count queued steals, waits for running jobs, on-time hits and synchronous misses. If these events occur, prioritize near-term selectors and compare loading and first-use order before adding another queue. [Vulkan pipeline creation cache control](https://docs.vulkan.org/refpages/latest/refpages/source/VK_EXT_pipeline_creation_cache_control.html) |
| Exact FIFO staging | [GSTextureCache::Read](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L8437) already keeps reusable synchronous buffers by format. The optional asynchronous mode has a separate recycled pool and can decline new snapshots when full. [GSTextureVK.cpp](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSTextureVK.cpp#L910) already persistently maps the buffer and selects a driver-dependent cache policy. | Prototype overlapping exact copies only after proving producer lead time, then compare the current single-buffer lifetime with multiple pre-issued slots. The optional asynchronous mode's snapshot limits are incompatible with promises to return an exact guest FIFO reply. Attribute convert, pass end, submit, GPU wait and CPU repack separately. |
| Vertex and index uploads | [GSDeviceVK.cpp](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L6383) already streams 16-bit indices and employs a fixed expand-index buffer where possible. [VKStreamBuffer.cpp](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/VKStreamBuffer.cpp#L203) already has memory-type selection, fenced reuse and bounded growth. An exhausted reservation can force an early submit. | Prioritize bytes per vertex and reservation pressure over index-width changes. Count failed reservations, alignment slack and restart reasons, and compare the resolved memory type. The source notes a prior temporal versus non-temporal store comparison on other devices, so treat that as existing work. [Android vertex format analysis](https://developer.android.com/agi/frame-trace/vertex-formats) |
| Paletted textures and feedback | [GSTextureCache.cpp](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L7597) already has GPU palette conversion and separate converted/indexed cache paths. [GSDeviceVK.cpp](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L1191) explicitly gates feedback paths for driver bugs and already preserves compatible render passes. | A/B the existing palette setting where it can be isolated, with format and preload status telemetry. Identify the resolved feedback route before pursuing more in-pass reads. The Mali vendor path and malisx2 have different rules, so require driver-specific pass traces and keep existing device-loss workarounds. |
| Android GS queue | [QueueSource](../../android/armsx2gs/gt4gs_queue.cpp#L87) copies a GIF record into an owned vector. Consumption borrows the vector through Release. Timing already splits GIF build, enqueue, fullness waits and consumer idle. | If allocation or copy is measurable, try a bounded recycled buffer pool before replacing the queue. Record queue depth and scheduled wake latency. A 2-vs-3 frames-in-flight comparison measures transport buffering, because CompleteVsync follows GS-side handoff. Correlate with actual display readiness using [the existing frame delivery analyzer](../../android/tools/analyze_frame_delivery.py). [Vulkan asynchronous presentation history](https://docs.vulkan.org/refpages/latest/refpages/source/vkGetPastPresentationTimingGOOGLE.html) |

Additional small source-local experiments:

- [VIF batching](../../native/mtvu_vif_batch.hpp) already groups
  packets in a DMA chain. The EE still copies guest data into the
  batch, the ring copies it in, and the worker copies out. The
  one-chunk worker path already swaps buffers to avoid reassembly.
  Measure bytes, occupancy and EE space waits before trying borrowed
  worker spans. Borrowing pins the ring tail until execution finishes,
  and guest RAM must still be snapshotted before it can change. Try
  a bounded owned buffer handoff if tail pinning is too expensive.
  [Linux SPSC circular buffer ordering](https://docs.kernel.org/6.2/core-api/circular-buffers.html)
- [MTVU flare emission](../../native/mtvu_journal.cpp#L97) builds a
  prefix and copies the payload to a scratch vector before ring
  publication. A two-span publication could remove that first payload
  copy. The common consumer already borrows complete records. Keep
  the owned path for chunks and pressure-driven draining, and verify
  provenance, record ordering and full-ring wakeup behavior.
- [The GIF scanner](../../native/mtvu_measure.cpp#L93) skips PACKED
  data without A+D and IMAGE runs in bulk. REGLIST advances a qword
  at a time without using its contents. If the scanner shows up in
  a profile, advance an exact qword range while preserving odd final
  padding, split calls and the next tag. Preserve A+D side effects on
  the acceptance path. [Scanner fixtures](../../native/mtvu_measure_fixture.cpp)
- [Android log forwarding](../../native/android_main.cpp#L40) drains
  a blocking pipe, flushes file outputs and forwards lines to logcat.
  High-volume instrumentation can plausibly add backpressure to the
  measured path. Compare trace-on and quiet controls and prefer sparse
  events or interval counters where feasible.
  [Perfetto ATrace](https://perfetto.dev/docs/data-sources/atrace)

### Exact icon FIFO route in the current code

[DoReadFifo](../../android/armsx2gs/gt4gs_replayer.cpp#L470) waits
through the ordered MTGS pointer command. On the GS thread,
[InitReadFIFO](../../third_party/armsx2/pcsx2/GS/GSState.cpp#L4802)
drains the back queue, checks overlap, drains again, invalidates
local memory, then reads the image into the transfer buffer. The
renderer already emits timing spans for these phases. Use those
boundaries to determine whether queued draws, overlap-triggered
flushes, target download or GS local-memory repacking explain the
remaining delay. The earlier timing join uses request size and time
overlap and rejects ambiguous matches. Passing one request ID through
all the stages would improve attribution of repeated-size bursts.
[Existing attribution script](../../android/tools/analyze_bspec_fifo_provenance.py)

For CT16 color, [the texture cache](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L8514)
already has GPU format packing at 2× and a direct RGBA8 transfer
followed by CPU packing at 1×. The experiment at 2× is therefore a
comparison of the existing conversion pass with an exact alternate
sampling/copy route. First identify how many texels and bytes each
route would move. A raw 2× source rectangle can cost more bandwidth
than the compact result. A compute pack could save the intermediate
image but still needs the original pixel-selection convention and
full GS swizzle/write-mask validation. Keep this behind the larger
queue-delay question.

After the GS reply, [PublishFifoReply](../../android/armsx2gs/gt4gs_replayer.cpp#L418)
copies from scratch to the queue response and
[QueueSource](../../android/armsx2gs/gt4gs_queue.cpp#L209) copies
into the caller's destination. Only measure eliminating the first
copy if those host copies show up. The current scratch allows an
extra qword beyond the requested bytes. A response-backed experiment
would have to provision that padding and prove exclusive use through
the matching completion, including timeout, error, close and reset.
The GS local-memory update still has to occur with the exact mask
and overlap semantics for later GS operations.

### Readback experiment split by queue and GPU work

There are two plausible changes with different timing targets.

1. **Check what the full deferred-draw flush costs.** The GS FIFO path
   has two back-queue drains around the overlap check. The texture-cache
   path separately calls `FlushBeforeReadback`, which emits *every*
   deferred draw. The generic `StretchRect` wrapper also flushes, so
   changing just the first call would leave a second full-flush point
   in the CT16 conversion path. The scheduler already supports
   `FlushDeferredDrawsFor`, but it tests texture identity and explicitly
   leaves GS block aliases to higher layers. First partition the
   recorded batch into draws that write or alias the requested source,
   draws required by those writes, and independent draws. Log counts
   and service time without changing order. Only consider narrowing the
   flush if a meaningful independent tail exists and its dependencies
   cannot be observed by the reply or earlier guest-visible operations.
   Include GS memory wraps, channel masks and pending clears in that
   analysis. Do not infer independence from a different Vulkan handle.
   [Readback and texture wrappers](../../third_party/armsx2/pcsx2/GS/Renderers/Common/GSDevice.h#L2168)
   [Pass scheduler contract](../../third_party/armsx2/pcsx2/GS/Renderers/Common/GSPassScheduler.h#L25)
2. **Remove the intermediate conversion image, if its pass costs
   enough.** The current path runs a nearest-sampled stretch that packs
   RGB5A1, then copies that intermediate to the mapped download buffer.
   An isolated compute alternative could write two packed pixels per
   32-bit storage word into a host-visible buffer. This avoids needing
   16-bit storage support for the paired path. If tested on odd extents,
   give rows an explicit padded stride and validate every returned pixel
   against the existing route. Capture the source selected by the
   current nearest sampling at actual rectangle offsets, above all at
   exact 2× boundaries. The guest-visible packed bytes and GS
   write-mask effects are the check. Measure whether compute avoids an
   intermediate store/load in practice and whether it competes with
   tiling. Keep the existing queue, packing semantics and fence-visible
   host read. A compute-dispatch win would reduce download work while
   leaving the earlier CPU queue delay to the first experiment.
   [Current fragment conversion](../../third_party/armsx2/bin/resources/shaders/vulkan/convert.glsl#L185)
   [Vulkan nearest sampling](https://docs.vulkan.org/spec/latest/chapters/textures.html)
   [Vulkan compute-to-host synchronization](https://docs.vulkan.org/guide/latest/synchronization_examples.html#_cpu_read_back_of_data_written_by_a_compute_shader)

### Display-only passes and interlace history

The [GS renderer](../../third_party/armsx2/pcsx2/GS/Renderers/Common/GSRenderer.cpp#L1138)
already has a cap-driven composition skip with an interlace history-only
mode. That path has a different purpose from making every displayed
frame cheaper. Keep 480i menus and 480p races as separate profiles.
The existing fast field-direct mode still calls merge and updates
field shift information. Its name alone does not establish that a
merge image is bypassed.

- **Profile the 480i menu by interlace mode.** In
  [GSDevice::Interlace](../../third_party/armsx2/pcsx2/GS/Renderers/Common/GSDevice.cpp#L1389),
  weave and bob have one pass after merge. Blend has weave plus a
  second pass. FastMAD stores field history in a doubled-height
  target and reconstructs in a separate pass. Measure GPU merge,
  deinterlace and present groups separately with the existing
  [stage analyzer](../../android/tools/analyze_gpu_passes.py). Keep
  uncapped and complete timestamp groups when comparing modes.
- **Look for an exactly equivalent one-circuit compose.** For a
  progressive, opaque, single-circuit frame with no GS feedback
  write, investigate carrying the source rectangle straight to the
  final presentation shader. First prove equivalence for clipping,
  clear color outside the display rectangle, internal-scale
  coordinates, alpha, filter and quantization. A merge followed by
  final scaling can apply two different sampling steps. Exclude
  screenshots, remote play, shader chains and other consumers
  until the same composited image is available to them. Preserve
  [the display geometry and new-frame markers](../../third_party/armsx2/pcsx2/GS/Renderers/Common/GSRenderer.cpp#L1367).
- **Fuse only the final read of a temporal path.** For interlace
  modes with persistent history, keep the history update exactly
  where it is. If reconstruction and output scaling dominate a
  qualified case, test whether the reconstruction can feed final
  shading without a separate offscreen image. Check opposite
  parity, first field after reset, camera/mode changes, cropping
  and high-contrast motion. Same-pixel input attachments can help
  pointwise composition, but filtered neighbor reads and history
  span beyond that case, and merging subpasses is driver-dependent.
  [Khronos tile-based rendering guide](https://docs.vulkan.org/guide/latest/tile_based_rendering_best_practices.html)

Use the stage attribution first. A display-only improvement needs
an observable reduction in those stages and identical composed
output for the qualified route. It should be assessed independently
from scene GPU cost and the Motegi FIFO opening.

### Configuration-first comparisons for steady racing

The [Android GS host](../../android/armsx2gs/gt4gs_host.cpp#L164) imports
`EmuCore/GS` keys from the base INI and then from its overrides.
[Pcsx2Config.cpp](../../third_party/armsx2/pcsx2/Pcsx2Config.cpp#L1171)
loads render-pass coalescing, texture preloading and the back-thread
request. These are candidates for controlled comparisons using the
same renderer binary. Verify the final resolved value in each arm,
since defaults, profile overrides and game settings can differ.

- **Coalescing on/off under the same 2× scene.** Compare attachment
  store/reload count, GPU time and additional CPU geometry copies.
  [The scheduler](../../third_party/armsx2/pcsx2/GS/Renderers/Common/GSPassScheduler.h#L34)
  copies geometry into bounded vectors for eligible independent
  draws. The payoff depends on otherwise separate runs targeting the
  same attachments. In the Motegi opening, separately check whether
  the FIFO-triggered full flush accumulates more queued work or
  reduces the total pass count. Confirm identical composed frames
  and FIFO bytes in both scenes. [Khronos tiler guidance](https://docs.vulkan.org/guide/latest/tile_based_rendering_best_practices.html)
- **GS back thread on/off with exact downloads.** The
  [policy](../../third_party/armsx2/pcsx2/GS/Renderers/Common/GSBackThreadPolicy.h)
  already allows the split on Vulkan with synchronized downloads.
  Look at total front and back CPU time, queue residence, and
  runnable delay for GS, VU and EE. Respect the resolved placement,
  including competition on shared performance cores. An apparent
  reduction on the front thread can be work moved to the back.
  [Existing GS back-thread metrics](../../third_party/armsx2/pcsx2/PerformanceMetrics.h#L113)
  [Perfetto scheduler events](https://perfetto.dev/docs/data-sources/cpu-scheduling)
- **Palette route with preloading held fixed.** Start with texture
  replacements, dumping and generated upscaling inactive in both
  arms. They can switch from GS block hashing to texel hashing and
  can disqualify indexed reuse. The game-hack mask can also reset
  palette conversion after parsing the setting. Verify that the
  actual sampled textures switch representation before interpreting
  a null result. Count hash/cache hits, vertex/fragment GPU time,
  and the bytes decoded or uploaded. Treat a preloading setting
  change as a separate comparison.
  [Texture cache routing](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L7990)
  [Game-hack masking](../../third_party/armsx2/pcsx2/Pcsx2Config.cpp#L1318)

### Sprite expansion and geometry attribution

The Vulkan [sprite vertex shader](../../third_party/armsx2/bin/resources/shaders/vulkan/tfx.glsl#L357)
already reconstructs quad corners from endpoint pairs. It fetches two
records from a storage buffer for each generated vertex, then selects
the endpoint components. The hardware renderer uses this route when
vertex expansion is supported and accurate ST/Q handling does not
require CPU expansion. The fallback calls `Lines2Sprites`. The local
memory software sprite route has separate depth, blending, texture and
readback constraints. It is not the same as CPU geometry expansion.
[Selection](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSRendererHW.cpp#L6433)
[Software eligibility](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSRendererHW.cpp#L11861)

- Count vertices uploaded, generated corners, GPU tiler cycles, and
  CPU expansion/staging time by primitive and expansion mode.
  Separate HUD/menu sprites from race triangles and AA1 expansion.
  The latter has its own geometry amplification, so disable-expansion
  as a global switch also changes eligibility for some AA1 work.
  A narrow same-input sprite A/B is a cleaner diagnostic.
  [Vulkan feature selection](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L5054)
- Position stream splitting targets fixed-function fetch. In the
  shader expansion path, inspect optimized SPIR-V and Mali compiler
  output before changing the format. The compiler may already
  eliminate discarded endpoint attributes. If geometry fetch still
  dominates, test a sprite-specific input record or per-instance
  endpoint attributes with one fixed quad index sequence. Check
  whether reduced buffer traffic pays for CPU repacking. Keep
  provoking vertex, UV/ST/Q, per-sprite far-edge sampling limits,
  coverage and depth identical. Also test the branch where a
  precision-sensitive sprite takes the CPU path.
  [Vulkan vertex input](https://docs.vulkan.org/spec/latest/chapters/fxvertex.html)
  [Arm index-driven vertex shading](https://developer.arm.com/community/arm-community-blogs/b/mobile-graphics-and-gaming-blog/posts/the-mali-gpu-an-abstract-machine-part-4---the-bifrost-shader-core)
- If route counts show small direct-memory sprites feeding an exact
  FIFO read, check whether the *existing* CPU renderer qualifies
  without first downloading a source or destination. That is a
  possible way to avoid a GPU submission entirely for a particular
  producer. Require the same GS bytes and next consumer output,
  including scaled or alpha-tested edge cases. Do not generalize
  this to GPU-owned sources, or to Motegi car icons without observing
  their producer draw classes.

### Feedback draws and exact subdraw reduction

[SendHWDraw](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L11067)
handles full barriers by walking a drawlist and issuing the applicable
color and depth barriers before each subdraw. It already scopes these
by framebuffer region, and the driver can resolve other draws to an
ordered attachment path. Vulkan rasterization-order attachment access
orders same-attachment accesses across fragments. It is not a general
replacement for a shader that samples another pixel or an arbitrary
GS alias. Check the actual selected route for each expensive draw
and retain the driver feature gates.
[Khronos rasterization-order attachment access](https://docs.vulkan.org/refpages/latest/refpages/source/VK_EXT_rasterization_order_attachment_access.html)

1. **Rank split states by actual cost.** The existing
   [pass traffic analyzer](../../android/tools/analyze_pass_traffic.py#L202)
   reports extra subdraws by primitive, overlap classification, shader
   and fixed blend. Join the largest groups to pass duration and CPU
   command recording. Estimated subdraw counts alone cannot establish
   a win. Measure feedback-heavy night/replay alongside a plain race.
2. **Use the existing disjoint-triangle experiment as the starting
   point.** [The triangle drawlist builder](../../third_party/armsx2/pcsx2/GS/GSState.cpp#L6882)
   already compares constituent coverage when the aggregate bound
   overlaps and applies a separation margin for its candidate merge.
   It counts constituent scan caps. Inspect aggregate-hit,
   disjoint and capped shares before redesigning anything. If most
   rejected opportunities sit behind the cap, compare CPU work for
   a conservative coarse occupancy filter before considering a larger
   scan cap. Mark every touched bin, including thickness/coverage
   margins, and only use an empty intersection as a fast proof of
   separation. Treat collisions and unsupported cases as ambiguous.
   A comparison must measure drawlist CPU time and total GPU time.
3. **Check color plus depth barrier calls separately.** Most draws
   may need only one aspect. If both are common and recording cost
   matters, isolate an A/B for submitting both dependencies together.
   A merged legacy stage mask can impose additional cross-stage waits,
   so fewer API calls alone are insufficient. A synchronization2
   comparison can express separate scopes per image where enabled.
   Validate render-pass self-dependencies, framebuffer-local scope
   and exact output before wider use.
   [Khronos synchronization examples](https://docs.vulkan.org/guide/latest/synchronization_examples.html)

### Texture uploads and alpha analysis

[Source::Flush](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L9115)
already unswizzles qualifying rectangles directly into mapped Vulkan
staging. In [PreloadTexture](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L10654)
that route needs a block-aligned rectangle and no alpha min/max request.
The fallback can reuse the most recent unswizzled level when its source
identity and memory write sequence match. Otherwise it expands to
scratch, may scan alpha, then uploads. Existing hash code already
uses page write tracking and has a raw block hash path for eligible
indexed windows. A new cache or unswizzler needs to beat these paths.

- **Attribute fallback bytes by reason.** Count direct staging success,
  alpha analysis required, cropped/block alignment mismatch, existing
  unswizzled-result reuse, texture map rejection and dedicated staging
  allocation. Group by pixel format and mip. Slice CPU time into hash,
  unswizzle, alpha scan and staging copy. Compare loading as well as
  repeated laps, because a first texture miss and a repeated update
  have different costs.
- **Fuse alpha reduction if expanded uploads dominate.** For a hot
  aligned format, compute exact alpha extrema from the decoder's
  vectors as they are written to staging. This could qualify an
  expanded upload for direct mapping without a second read of the
  mapped memory. Preserve the texture's exact visible rectangle and
  alpha expansion rules. Fold partial edges over only their valid
  pixels, preserve TEXA/AEM and CLUT behavior, and compare both
  extrema and complete decoded bytes. Keep the existing hash-result
  reuse path in the comparison so a fusion does not re-decode content.
  Check results from the actual GS alpha-test and blending decisions
  changed by those extrema.
  [Current alpha reduction](../../third_party/armsx2/pcsx2/GS/GS.cpp#L1511)
  [Arm Advanced SIMD intrinsics](https://arm-software.github.io/acle/neon_intrinsics/advsimd.html)
- **Check row padding and upload ring pressure.** In
  [GSTextureVK](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSTextureVK.cpp#L335),
  Update sizes from the source pitch aligned to the device's row-pitch
  alignment. Map sizes from the requested width. Count payload and
  padding separately for clipped updates, plus forced submissions
  and dedicated allocations. If wide source pitch is frequent, test
  repacking only clipped, valid row bytes into the destination pitch
  and compare CPU copying plus submit cost. Preserve block extent,
  mip indices and Vulkan copy alignment. Host image copy is a later
  feature-gated comparison for suitable images only after measuring
  the current upload path.
  [Vulkan image copy addressing](https://docs.vulkan.org/guide/latest/image_copies.html)
  [Khronos host image copy sample](https://docs.vulkan.org/samples/latest/samples/extensions/host_image_copy/README.html)

### EE instruction locality and Android cold startup

[Android CMake](../../android/native/CMakeLists.txt#L136) sorts and
hashes generated EE files, archives them into `ps2game`, then
links the runtime and the archive into `libgt4.so`. The source file
order does not prove the final text layout, particularly with
separate ELF sections. [The entry validator](../../scripts/ee_entries.py#L90)
checks guest addresses against their registered unit and entry IDs.
This suggests an experiment in host text placement that preserves
the existing guest entries and code semantics.

- **Separate disk/loader work from first execution.** During cold
  startup and first track load, attribute native library mapping/
  relocation, first execution of EE/VU text, disc reads, and GS
  pipeline creation separately. The optional Android GS library is
  opened with `RTLD_NOW | RTLD_LOCAL` in
  [the renderer sink](../../native/gs_stream/armsx2_gs_sink.cpp#L91).
  Profile it separately from `libgt4.so`. The APK already uses
  modern JNI library packaging. Keep the same packaging, symbol
  stripping policy and ELF alignment in a layout A/B.
  [Android 16 KB page support](https://developer.android.com/guide/practices/page-sizes)
  [Android Simpleperf](https://developer.android.com/ndk/guides/simpleperf)
- **Try host unit/function ordering before changing EE emission.**
  If instruction fetch or cold code faults are material, correlate
  samples with the actual unstripped build and map. The current
  default link order versus an LLD symbol order derived from observed
  first-use clusters could isolate text locality. Keep a held-out
  track and menu/replay sequence. An order file only moves at the
  symbol granularity that the linker sees. If many guest entry
  labels live inside one emitted function, intra-unit layout requires
  a separate emitter or post-link experiment. Preserve table
  resolution, line/symbol provenance, exact game-state checks and
  race timing. Compare page faults and instruction-cache/TLB counters
  where supported, and measure resident text and binary size.
  [Clang temporal profiling and symbol ordering](https://clang.llvm.org/docs/UsersManual.html#cmdoption-ftemporal-profile)
- **Treat post-link block reordering as a later tool-fit question.**
  BOLT supports AArch64 ELF but reconstructs control flow and relies
  on its handling of indirect branches and jump tables. Its preferred
  input includes unstripped symbols and relocation information.
  For generated C++ with entry switches, first assess branch table
  reconstruction, debugger/build-ID handling, Android loader and
  APK alignment, before trusting transformed output. Layout gains
  from other applications do not estimate Retroid gains. The project
  restricts PGO builds to publication candidates.
  [LLVM BOLT requirements](https://github.com/llvm/llvm-project/blob/main/bolt/README.md#input-binary-requirements)

### Driver-cache contention and duplicate shader work

[VKShaderCache](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/VKShaderCache.cpp#L674)
serializes the whole opaque driver cache on its writer thread, normally
at most once a minute while dirty. TFX creation passes that same
cache to the driver on both the GS thread and the precompile workers.
The application mutex protects cache lifetime and reset. Vulkan permits
simultaneous accesses on this internally synchronized cache, which
does not establish that the driver executes them without contention.
The writer separately hashes and saves the output. The current timer
covers the entire cache flush, so it cannot attribute any stall to a
driver snapshot versus CPU hashing or file I/O.
[Vulkan pipeline cache synchronization](https://docs.vulkan.org/spec/latest/chapters/pipelines.html)

- **Split cache activity into timed phases.** Trace the size query,
  snapshot, bytes serialized, hashing and save separately, alongside
  the existing TFX module and driver intervals. Capture a long enough
  workload for periodic dirty saves. If pipeline creation stretches
  only when snapshots overlap, compare queueing snapshots during a
  safe menu/loading period or seeding a separate worker cache and
  merging at a quiescent point. The latter can duplicate cached data
  and miss cross-worker reuse. Keep dirty tracking, compatibility
  checks and atomic writes. If the cache grows between size query and
  copy, record `VK_INCOMPLETE` separately from actual driver errors;
  current code leaves the cache dirty for a future flush. Measure
  next-session first-use costs as well as current-frame stalls.
- **Look for duplicate module builds across distinct pipelines.**
  [The module getters](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L8400)
  release the module-map mutex before building, then insert and discard
  a redundant module if another thread won the same key. Different
  full pipeline keys can share that module key. Count duplicate
  builds split by module key, GS/worker origin and whether shaderc
  ran. If material, try grouping precompile jobs by already-built
  modules or assigning in-flight module work to one worker. A
  frame-critical caller waiting on that worker may cost more than
  the duplicate, so compare worst first-use latency as well as
  cumulative CPU. Keep publication safe through shader cache reset
  and game changes.
- **Measure the driver-cache hit separately from the SPIR-V hit.**
  Where pipeline creation feedback is supported, log its validity
  and application-cache-hit flag with the existing timestamps.
  A valid hit can still take time in the driver. This distinguishes
  a retained shader module from whether the driver reused its
  pipeline work. Compare cold, warm and warmed-by-worker first use.
  [Vulkan pipeline creation feedback](https://docs.vulkan.org/refpages/latest/refpages/source/VkPipelineCreationFeedback.html)

### Android swapchain backpressure

The Android Vulkan path already labels presents with GOOGLE display
timing IDs, with desired time zero, and polls bounded asynchronous
history every fourth present when supported. It also calls
`AcquireNextImage` at the tail of the previous present. The next
present can reuse that cached result. An acquire stall attributed
only by the thread's current frame can therefore be charged to its
predecessor. The existing logs carry swapchain generation, present
ID, submit ID and acquire start/end. Join by those identifiers before
drawing conclusions from a CPU stack or aggregate wait count.
[Present and early acquire](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L2660)
[Cached acquire and Android timeout](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/VKSwapChain.cpp#L1070)
[Khronos presentation history](https://docs.vulkan.org/refpages/latest/refpages/source/vkGetPastPresentationTimingGOOGLE.html)

- **Identify the limiting queue.** Read swapchain minimum, requested
  and returned image counts, and present mode alongside the separate
  GS transport VSYNC limit. Check if a late frame had a long acquire,
  a GPU completion past its intended latch, or a ready image delayed
  after handoff. Split acquire call time from GPU waiting for the
  acquired image semaphore. Classify missing timing IDs separately
  from measured long gaps. [Existing handoff analysis](../../android/tools/retroid_handoff_timing.sql)
- **Vary image count only if acquisition is the bottleneck.** The
  renderer already requests three images for mailbox or direct WSI
  and otherwise starts from two, then clamps to device limits.
  A FIFO request for one extra image is meaningful only if the
  actual count changes. Compare same cadence, same queue topology
  and game input, and report ready-to-display age and latency
  together with gap counts. More buffered work can improve
  throughput while increasing input-to-display delay.
  [Image-count selection](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/VKSwapChain.cpp#L709)
- **Move acquisition only within the existing ownership contract.**
  If head-of-line blocking is confirmed, compare early acquire to a
  finite retry at the latest useful submit point, keeping all
  surface transitions and acquired-image ownership explicit.
  Validate pause/resume, resize and surface loss. Preserve the
  bounded acquire behavior and keep present wait semaphores tied
  to safe image/fence lifetimes. A fence for GPU draw completion
  alone does not prove that presentation has retired a semaphore.
  [Khronos swapchain semaphore reuse](https://docs.vulkan.org/guide/latest/swapchain_semaphore_reuse.html)

### Disc I/O ahead of guest completion

The Android build links the pinned donor `disc.cpp` and the FSV
capsule selected by [Android CMake](../../android/native/CMakeLists.txt#L305).
The recovered donor source has a separate disc Reader and optional
Probe. The FSV path calls `disc::ready(lsn, count)` when it accepts a
request and again on the scheduled guest job. In the donor, a false
result at execution defers the job by 1,000 guest microseconds. Android
currently provides only a Reader, so the probe succeeds and the
scheduled job reaches `pread` synchronously. This gives a concrete
place to start read-ahead and a reason to leave the probe's guest
readiness result alone in a timing-preserving experiment.

- **First test host-only read-ahead.** Use the first accepted
  offset/length as a hint for a bounded advisory page-cache request
  on supported descriptors. The scheduled job still reads exact
  bytes through the original path. Record request-to-due lead time,
  I/O service time, and which descriptors actually honor the hint.
  Independent of the hint, preserve the existing zero-fill of short
  reads and the original byte range. Check simultaneous requests,
  streamed reads and boot reads that do not pass through the FSV
  probe. [Android Reader](../../native/android_main.cpp#L82)
  [POSIX file access advice](https://pubs.opengroup.org/onlinepubs/9699919799/functions/posix_fadvise.html)
- **Consider a bounded host extent cache only if loading is I/O-bound.**
  Pull the requested extent into owned staging ahead of the due
  time. Consume only an exact ready match and otherwise retain
  the synchronous fallback at the original guest job boundary.
  Host completion must never write guest RAM or fire SIF completion
  from the worker. Keep the original destination clipping, reset
  and close order. A missed prefetch should cost at most bounded
  extra I/O and memory, and must not add a guest reschedule.
- **Split memory work from I/O.** FSV allocates a temporary vector
  then copies into guest memory; IOP reads additionally use byte
  writes. If a warm profile points to allocation or copying, try
  reusable bounded scratch before touching guest bus writes.
  The [existing FSV overlay](../../scripts/fsv_trace_overlay.inc)
  has LSN, count, destination and a costly per-byte CRC. Use sparse
  timing for the performance comparison and CRC coverage for byte
  parity in a separate capture.

### Audio CPU costs without changing guest audio timing

The [SPU2 capsule](../../scripts/prepare_spu2_runtime.py) mixer already
skips fully off voices. An active voice with zero fixed volume can
still decode blocks, advance its envelope and address, and generate a
guest interrupt on a block crossing. The host output toggle is
therefore a comparison of the output path unless the trace also
confirms what happened to guest mixing. In a music-heavy menu and a
full grid, count active voices, decoded blocks and host audio enqueue
time separately.

- **Prefer exact low-risk loops first.** The final stereo mix loop
  applies two fixed master gains and saturates. Check LLVM remarks
  and ARM64 output for this loop before writing intrinsics. For ADPCM,
  the two predictor history samples make arbitrary parallel decoding
  within a block unsafe. Count predictor-zero blocks first. Only that
  scoped path can vectorize extraction and sign/shift directly,
  while committing the last two samples and exact loop flags as usual.
  Validate all header shifts, clipping, wrap, loop flags and interrupt
  order. [LLVM vectorization diagnostics](https://llvm.org/docs/Vectorizers.html)
  [Arm Advanced SIMD intrinsics](https://arm-software.github.io/acle/neon_intrinsics/advsimd.html)
- **Skip accumulation only for provably silent fixed-volume voices.**
  A candidate path can omit interpolation and addition when both
  fixed gains are zero. It must execute the same position, envelope,
  block decode and IRQ transitions, and keep volume sweeps on the
  ordinary path. Compare mixed PCM, voice state and guest interrupt
  trace. Introduce this only if profiles and muted-voice counts are
  substantial enough to offset another path.
- **Measure host copies separately.** [FrameRing](../../native/pacing.cpp#L174)
  uses modulo and two scalar stores per accepted frame. Two bounded
  contiguous copies across a wrap can preserve frame order exactly.
  Compare this independently of [resampler](../../native/pacing.cpp#L121)
  math, keeping the same ratio, cross-block history and rounding.
  Check overflow, short reads, wrap, sink underruns and late frames.

### IOP instruction and event attribution

The retained donor IOP executes one instruction per budget step. It
fetches RAM or a special trampoline, advances `pc/npc`, decodes a
nested switch, restores register zero and checks for a pending thread
switch. The HLE trampoline is dispatched within that loop and has
the same switch check. The kernel limits a running thread's budget
at the next event and orders equal-cycle events by insertion
sequence. Events include audio ticks, disc jobs and DMA completion.
[The current performance scope](../../scripts/prepare_perf_runtime.py#L53)
bundles execution and event work into `iop_run`.

- **Attribute before optimizing.** Split time and counts into
  instructions, HLE dispatch, event handlers, and idle advancement.
  Rank executed guest PCs and module ownership in each scene.
  A high `iop_run` measurement with few interpreted instructions
  could instead be audio or disc work. Use sparse phase counters
  and profiling symbols, rather than tracing every interpreted
  instruction in the timing run.
  [Simpleperf](https://developer.android.com/ndk/guides/simpleperf)
- **Measure repeated decode only if interpreter CPU is material.**
  A bounded software decode cache keyed on the fetched instruction
  word could cache operand fields while continuing to run existing
  handlers and perform the original fetch. A PC-only cache would
  need write and reset invalidation, including aliases and module
  reloads. Compare code/data cache footprint and branch behavior.
  If one known module dominates, a small ahead-of-time translation
  is another candidate with unchanged guest switch/interrupt exits,
  exact delay slots and a counted fallback. Avoid runtime code
  generation. Modern compilers can already lower switches to
  jump tables, so inspect the generated dispatch before considering
  an alternate interpreter layout.
  [GCC interpreter dispatch background](https://gcc.gnu.org/onlinedocs/gcc-14.2.0/gcc/Labels-as-Values.html)
- **Keep event order when reducing heap work.** Measure pending
  event depth, active handler mix, and allocations first. The donor
  already advances to the next event when idle. A small reserved
  event container or an optimization for plain tagged jobs is only
  justified if queue housekeeping shows up. Preserve exact
  `(cycle, sequence)` ordering, handlers that schedule more work
  at the current cycle, immediate yield points and save/load
  order. Do not combine recurring jobs across a point an IOP
  thread or guest interrupt could observe.

### VIF unpacking and packet tails

The recovered VIF capsule used by [Android CMake](../../android/native/CMakeLists.txt)
has a format-specialized unpack table for unmasked mode-0 packets
without fill cycles. Each vector still widens or copies its components,
masks the destination address and updates the write cycle. Masked,
fill, packed color and row-accumulating formats retain the general
path. The EE shadow skips most unpack data work except where it must
advance observable row state. The worker enters the same transfer
API through [the MTVU bridge](../../native/mtvu_bridge.cpp#L24).

- **Measure a format histogram by worker and EE shadow.** Record
  component count, input width, signedness, output vectors,
  STCYCL class, mask/mode and whether destination wrap or a split
  packet occurs. Command counts alone give equal weight to a
  one-vector write and a 256-vector write. Keep parsing, guest
  dispatch and worker unpack time distinct.
- **Try a contiguous fast path for the largest exact cohort.**
  Unmasked V4-32 with no cycle skip can copy a contiguous span before
  destination wrap and a second span after wrap if needed. For a
  common V4-16/8 cohort, compare scalar and compiler-vectorized
  widening, then explicit NEON only if it is still a measured
  bottleneck. Preserve raw lane bytes, signed extension, TOPS,
  exact input consumption and guest wrap. Keep general-path
  behavior for STMOD accumulation, masked writes and fill cycles.
  Cover zero-encoded 256 counts, short and odd tails, starting
  offsets at the last VU qword and split DMA transfers.
  [LLVM vectorizer diagnostics](https://llvm.org/docs/Vectorizers.html)
  [Arm Advanced SIMD intrinsics](https://arm-software.github.io/acle/neon_intrinsics/advsimd.html)
- **Avoid compacting a pending suffix only if compaction is hot.**
  The transfer path already parses complete, unstalled input
  directly. When more bytes are pending, it appends and erases
  consumed words from the front. Count copied leftovers and stall
  resumes before adding a cursor. An implementation must expose
  only logical unread bytes to verification and state writing,
  preserve data through resume/reset, and bound retained capacity.
  Keep `GT4_MTVU_VERIFY` comparisons for VIF state and ordered
  PATH1 data, and compare downstream FIFO/frame results.
  [Runtime capsule derivation](../../scripts/prepare_perf_runtime.py)

### Actual EE call and dispatch paths

The recovered v2.00 translated units already emit direct calls for
known targets, including cross-unit calls with fixed entry IDs.
Cross-unit branches can already use a required host tail call. The
remaining indirect guest calls use `call`, set the guest target,
check depth, and route through the central dispatcher. The dispatcher
checks unwind/idle and runs call-site and target hooks before resolving
a unit, entry ID and host function pointer. The
[EE performance scope](../../scripts/prepare_perf_runtime.py#L55)
wraps the outer dispatch including execution of translated code.
A large `ee_dispatch` subtotal therefore does not show that lookups
or indirect branches are hot.

- **Isolate the actual resolver.** Count dispatches by source of entry
  and classify known direct transfers, indirect guest calls, event
  re-entry and genuine misses separately. Sample resolver addresses
  or use sparse scoped counters. If the runtime unit-size division
  survives in AArch64 and matters, the pinned regular unit table
  suggests testing a prevalidated shift for power-of-two unit size.
  Preserve the existing index/span and module fallback for other
  configurations. Check the code layout and data cache effect of any
  larger direct entry table before using one.
  [Generated entry resolution checks](../../scripts/ee_entries.py#L90)
- **Target stable indirect call sites only.** A narrow ahead-of-time
  guard on an observed stable target could dispatch a fixed host
  entry. Keep the full dispatcher for other targets and any call
  where the existing frame, display or license behavior applies.
  Do not move preemption, delay-slot work, the depth check or guest
  return-PC validation. A lookup-only optimization inside the common
  path is easier to validate than bypassing these hooks at each site.
  Include both discs and malformed or missing entry controls when
  qualifying a shared dispatcher change.
  [License dispatch hook](../../scripts/license_guard_overlay.inc)
  [LLVM indirect-call promotion implementation](https://llvm.org/doxygen/IndirectCallPromotion_8cpp_source.html)

### VU microcode upload invalidation

The recovered VIF capsule already compares each uploaded MPG
instruction against the destination and calls `code_changed` only
if bytes changed. In this path an identical upload does not evict
AOT slots. One changed instruction, however, increments the whole
unit's generation and dirties the image-wide flag scan. The
recovered memory capsule also calls `code_changed` for direct EE
stores to VU code space, and state restoration invalidates both
units. The [AOT overlay](../../scripts/vu1_aot_overlay.inc#L61)
keys its positive and negative slots on that generation.

- **Separate unchanged MPG copy work, real image changes and other
  invalidation causes.** Count bytes compared, bytes changed,
  generation bumps and subsequent AOT misses by writer. If
  unchanged MPG compare consumes time, consider comparing the
  contiguous prefix and wrap suffix once each. If changed uploads
  dominate, compare whole-span copying against copying changed
  8-byte words only. The latter can move less data for sparse
  patches. Retain one generation update for a changed upload.
  Include a zero-encoded 256 count, final-instruction wrap and
  a changed immediate word in the controls.
- **Avoid repeating program qualification only if change locality
  is useful.** Identity binds reachable instruction bytes and two
  image-wide flag-reader properties. If real changes repeatedly
  touch code outside a hot entry's dependency set, measure the
  opportunity with a dry run before adding per-region tracking.
  A retained positive entry would need proven unchanged reachable
  bytes, unchanged image flags, and invalidation on every writer,
  reset and restore. A changed reachable branch can change the
  reachable set itself. Keep every negative slot conservatively
  invalidated. Separately, caching the image-wide status bit once
  per current generation is a smaller first-use experiment and
  needs no dependency metadata.
  [Program identity format](../../tools/vu_recomp/src/program_identity.hpp)
  [Registry identity fixtures](../../tools/vu_recomp/tests/vu1_aot_registry_test.cpp)
- **Measure descriptor lookup before indexing it.** Positive steady
  hits already skip all scans and hashes. If lookup remains visible
  during genuine generation churn, compare a compact generated
  key/entry order or direct entry range against the existing walk.
  Keep full digest and flag checks on acceptance. A compact lookup
  helps only if table search is material compared with reachability
  and digest cost.
  [LLVM compact hash table tradeoffs](https://llvm.org/doxygen/DenseMap_8h.html)

### Timing attribution and comparison coverage

[The Android submit trace](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L2305)
reads completed timestamp queries without a wait flag. Its query pair
brackets the draw command buffer. An optional initial upload buffer
can precede it. Only the final submit can acquire the optional
GPU-end-to-monotonic calibration in this path, and the trace records
its deviation. [The frame join](../../android/tools/analyze_gpu_frames.py#L69)
requires a contiguous submit range and one final submit and already
marks dedicated uploads excluded.

- **Separate work from deadline residence.** A sum of draw-buffer
  durations omits initial uploads and gaps between submits. It is
  useful as a workload measure for complete groups. It is not the
  elapsed time from first host dispatch to final GPU completion.
  For suspected queue starvation, correlate host enqueue, GPU
  timestamp span, fence-ready and present separately. If calibration
  exists, require its deviation to be small compared with the
  effect under study. Never fill an uncalibrated GPU timestamp
  directly into the host clock timeline.
  [Khronos calibrated timestamps](https://docs.vulkan.org/features/latest/features/proposals/VK_EXT_calibrated_timestamps.html)
- **Compare join coverage alongside results.** The
  [delivery analyzer](../../android/tools/analyze_frame_delivery.py#L40)
  only links unique fences and distinguishes reported-ready fallback
  timestamps. The [pass analyzer](../../android/tools/analyze_gpu_passes.py#L53)
  can include capped markers or untimed copies in broad cohorts.
  Report these rates and compare the uncapped complete cohort
  independently. A change in which frames are measurable can
  change the apparent tail. Report missing/ambiguous records as
  unknown rather than counting them as on-time. Keep trace-enabled
  and trace-light runs distinct and inspect trace loss statistics.
  [Perfetto trace statistics](https://perfetto.dev/docs/analysis/sql-tables)
- **Treat race segments as paired repetitions.** Compare equivalent
  intervals after the same guest marker and with the same camera,
  input, thermal bracket and cache policy. Keep paired per-run
  differences and worst stalls in addition to distributions of
  individual frames. Adjacent frames share queue debt and heat, so
  hundreds of frames in one run do not establish hundreds of
  independent repetitions. Distinguish an effect on consecutive
  display gaps from one on isolated slow GPU draws.

### Where the existing flare route can expand

The [EE qualifier](../../android/native/flare_producer_trace.inc#L67)
checks a particular caller, exact object and destination, and
light-only fields before setting the trial bit. The
[MTVU packet path](../../native/mtvu_runtime.cpp#L1083) can already
carry typed tags for 187, 121 and 85 qwords on one continuation,
plus the empty one-qword variant on another continuation. This
means identifying a familiar packet at the GS cannot establish
that the guest has no other use for its visibility bytes. The
renderer also requires a qualified transfer and has a CPU-local
atlas fallback that still returns the exact FIFO reply.
[Renderer qualification and fallback](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L333)

- **Find which fallback is worth qualifying.** For a day, mixed
  lighting and night replay, tally exact visibility reads by
  rejection stage. Distinguish EE route rejection, renderer source
  rejection, local atlas fill, absent typed consumer and unknown
  provenance. Pair each count with queue and download cost and
  long-gap overlap. Packet length is useful for diagnosis but is
  insufficient as an eligibility rule.
- **Require a complete producer-to-consumer proof for the next route.**
  Start with one known consumer family and check whether access
  remains confined to the observed DMA/VU chain, including copied or
  aliased guest addresses and naturally zero outputs. Compare the
  accurate FIFO, exact composed output, mixed ordinary reads and
  simulation-state identity on the same inputs. Include atlas slot
  reuse, reordered jobs, camera changes and negative controls.
  Qualify the new route independently, keeping other fallbacks intact.
- **Keep occlusion queries out of the exact reuse experiment.**
  Vulkan queries report passing samples; the non-precise form may
  provide only a nonzero count. Even precise counts do not reproduce
  the guest's per-location color values and weighting by themselves.
  A same-frame GPU query result could support a separately qualified
  visual algorithm, but it should not replace exact bytes for a
  consumer whose visibility calculation is still unknown.
  [Vulkan query result and sample-count rules](https://docs.vulkan.org/spec/latest/chapters/queries.html)

### EE RAM access locality and mirror classification

The recovered donor memory header already inlines direct low RAM
and scratchpad for load/store helpers. It uses fixed-width copies
to preserve alignment and aliasing behavior. Other addresses call
the runtime resolver, which gives scratchpad priority, maps
physical RAM mirrors, and separates VU, I/O, ROM and unmapped
regions. VU accesses in that slow path synchronize MTVU, and
code-space writes can change AOT generations. The Android build
uses the pinned capsule and generated headers, so any proposed
narrow path needs comparison against both read and write semantics.
[Android runtime composition](../../android/native/CMakeLists.txt#L297)

- **Count slow RAM separately from hardware.** Sample by operation
  width, mirror class and guest call site. Ordinary low RAM is
  already fast. Only if resolved RAM mirrors account for meaningful
  CPU should a second inline branch translate a precisely checked
  mirror class. It must follow scratchpad classification, prove
  the entire access is within valid host RAM, and defer other
  addresses to the unchanged resolver. Test width boundaries,
  high aliases, I/O, scratchpad, ROM defaults and VU
  synchronization/invalidation.
- **Check the generated memory instructions before rewriting.**
  Constant-size copies may already be scalar or vector loads and
  stores in the host assembly. Keep their legal byte semantics and
  avoid introducing assumptions about alignment or effective type.
  If an identified hot emitted loop performs many checks of the
  same guest RAM range, a single range proof can be worth testing
  ahead of an exact fast loop. Do not fuse memory operations over
  an intervening guest-visible write, preemption or hardware access.
  A guarded fallback and differential tests for unaligned
  load/store pairs and accesses at memory edges are required.
  [LLVM load, store and memcpy semantics](https://llvm.org/docs/LangRef.html)

### Save-related frame stalls and durable commit

The [SIO2 overlay](../../scripts/prepare_memcard_flush.py#L26) writes the
dirty card synchronously after 50 quiet guest VBlanks. Its callback
runs on success and a failure leaves the card dirty for retry.
[The card writer](../../native/memcard_store.cpp#L40) writes a complete
temporary image, synchronizes the file, renames it and synchronizes
the parent directory on Android. [Pause and exit](../../native/window_sdl.cpp#L196)
also flush a pending save. That is a plausible cause of isolated
save/menu stalls, with no source-only evidence of its frequency
during steady racing.

1. Attribute CPU snapshot time, file write, file sync, rename,
   directory sync and callback separately to the frame. Measure
   only on a disposable card and preserve the old/new image
   controls in [the fixture](../../native/memcard_store_fixture.cpp).
   Keep this separate from first-use shader and disc-read timing.
2. If normal foreground sync is material, consider a single writer
   for an immutable generation of the card. It can write and sync
   in the background while the guest keeps using live RAM. Publish
   results back on the owner thread, clear dirty only if that
   generation is still current, and retain retry on failure. Keep
   one writer per card and shutdown/parking completion for the
   last dirty generation. Test a newer save arriving during an
   older commit, failure after rename, pause/exit and interruption
   before commit. Compare worst stall, snapshot copy cost and time
   to durable save. Foreground process death before the worker
   commits would widen the durability window, so qualify that
   interval explicitly before treating the change as equivalent.
   [Android atomic file semantics](https://developer.android.com/reference/androidx/core/util/AtomicFile)
   [Linux file and directory fsync semantics](https://man7.org/linux/man-pages/man2/fsync.2.html)

### Live controller work absent from replay

The Android activity forwards a motion event's ten gamepad axes via
separate JNI calls and then forwards the event to SDL. Each JNI
call queues one event under the same mutex. The game thread swaps
the queue into a fresh vector and drains it at VBlank before polling
SDL and merging the virtual pad. Replay applies the recorded state
directly and bypasses this work. This explains why a replay alone
cannot measure input-queue contention.
[Native event drain](../../native/window_sdl.cpp#L297)
[VBlank input selection](../../native/window_sdl.cpp#L500)
[Android JNI performance guidance](https://developer.android.com/ndk/guides/jni-tips)

- Profile controller event count, JNI and mutex time, queue high
  water and drops, SDL refresh, and selected-device rescan cost
  during live input. A periodic device scan is distinct from
  per-frame polling. Compare fallback-only and SDL-recognized pads
  because they exercise different selection paths.
  [SDL polling and device scan](../../native/host_io.cpp#L351)
- If material, batch a motion event across JNI once and recycle
  two reserved native vectors for producer and drain. Preserve
  relative order with key edges and the current priority of
  trigger axes. Both Android trigger names can write the same
  logical trigger and hat axes also overwrite D-pad bits. A generic
  latest-value map could therefore change input. Use a live input
  comparison of the merged per-VBlank pad state with a positive
  control containing button edges, hat transitions and both
  trigger axes. Keep focus/disconnect behavior and check input
  age at consumption in addition to frame time.
  [Current fallback axis mappings](../../native/host_io.cpp#L212)

### Vulkan target allocation and pool churn

[FetchSurface](../../third_party/armsx2/pcsx2/GS/Renderers/Common/GSDevice.cpp#L814)
scans pools for usage, format, exact dimensions and mip count. It can
flush deferred draws if the match is waiting in deferred recycling,
and can purge the pool and retry when allocation fails. The existing
pool already has device-specific size and aging policies. Vulkan
[texture creation](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSTextureVK.cpp#L87)
requests dedicated allocations for common large render/depth sizes and
retries without that flag on failure. A slow request may therefore be
pool traversal, an induced draw flush, image allocation or destruction.

- **Track the reason for surface creation, not just peak memory.**
  Count exact-key hits, same-frame reuse refusals, deferred recycling
  flushes, allocations, dedicated fallbacks, purges and bytes in
  flight by scene. Report per-transition wall time. Determine
  whether allocations occur in pairs of alternating dimensions
  or from one-off high-water behavior.
- **Try reuse for a proven repeating dimension pair.**
  [ResizeRenderTarget](../../third_party/armsx2/pcsx2/GS/Renderers/Common/GSDevice.cpp#L1559)
  can copy preserved history and either recycle or delete the old
  target. For a display-only target with stable alternating sizes
  and a verified matching usage, compare recycling/retaining exact
  dimensions to the old path. Preserve initialization, temporal
  history and fence lifetimes. Do not round target sizes without
  checking every consumer of physical dimensions and valid rects.
- **A/B allocation policy only when creates dominate.** Compare
  dedicated versus allocator suballocation for one repeating target
  class, independently of pool age. Record memory budget/usage
  estimates if exposed, peak resident device allocations, driver
  allocation time, and GPU pass time. An allocator change can
  trade CPU allocation overhead for fragmentation or change driver
  layout behavior. Keep recovery and memory-pressure cases.
  [Vulkan memory budgets and suballocation](https://docs.vulkan.org/spec/latest/chapters/memory.html)

### Unwritten attachment stores and feedback copy regions

[Vulkan draw setup](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L10601)
can retain a matching depth attachment through color-only draws to
avoid restarting a render pass. Some passes may therefore carry an
aspect they never write. Destination-alpha setup is a distinct example:
it samples color and prepares stencil in its own pass, using the
shared depth/stencil target and its current store policy.
[DATE setup](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L10138)

- Count passes with zero depth writes and zero stencil writes
  separately, including load clears and second passes. On a feature-
  compatible device, try a store-none variant only for a pass where
  the relevant aspect is guaranteed unwritten through its end.
  Use a prepass whose pipeline and accesses establish that property
  before opening it, or observe complete pass data before attempting
  a more general scheduler change. Check combined-depth/stencil
  restrictions and later reads. STORE_NONE has different
  synchronization semantics when a preceding store no longer
  performs the dependency, so qualify barriers and later loads.
  [Vulkan store operations and read-only access](https://docs.vulkan.org/spec/latest/chapters/renderpass.html)
- The existing clone path can already copy separate draw and sample
  rectangles when they are disjoint and cheaper than their union.
  Its decision is made on original rectangles, then a copy-area
  policy may snap their extents. Count original versus actual copied
  area, and check separation of the *final* rectangles before
  changing that heuristic. Compare larger single copies against
  extra per-region command cost. Keep the recorded full render-area
  default as a control. The source documents poor results from a
  generic shrink-the-render-pass experiment on other tiled devices,
  so area alone is not a reason to reopen it.
  [Clone and region selection](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L10635)
  [Existing attachment policy analyzer](../../android/tools/analyze_pass_traffic.py)

### Exact alpha-test elimination and early fragment rejection

The [hardware renderer](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSRendererHW.cpp#L4397)
already retries alpha-test simplification after it learns the direct
texture's alpha bounds. It excludes potential channel shuffles and
can update color/depth masks when outcomes are uniform. The
[alpha-fail path](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSRendererHW.cpp#L11072)
already drops a second pass if it writes neither color nor depth,
and disables depth shader output when depth writes are off.
[TFX](../../third_party/armsx2/bin/resources/shaders/vulkan/tfx.glsl#L1809)
uses explicit early tests only for a configured ROV case.

- **Identify fragment-heavy shader states first.** Correlate texture
  alpha ranges, alpha-test mode, depth output, discard/coverage,
  destination-alpha test and second-pass counts with actually
  expensive draws. Analyze those compiled shaders on G77 and use
  device counters if available. More depth rejection is useful only
  where it avoids meaningful fragment work. Do not globally force
  early tests, since the relative order of discard, depth updates
  and storage writes can change visible and readback results.
  [Vulkan fragment operation ordering](https://docs.vulkan.org/spec/latest/chapters/fragops.html)
  [Arm Mali Offline Compiler](https://developer.arm.com/Tools%20and%20Software/Mali%20Offline%20Compiler)
- **Try tighter conservative bounds only for a recurring state.**
  A small sampled window of an atlas can have uniform alpha when
  the whole texture's bounds span the threshold. Explore whether
  existing valid block or region metadata can give a conservative
  bound sufficient for the current `TryAlphaTest` logic. Include
  every filter tap and mip, the wrap/clamp footprint and palette/
  texture-function alpha changes. Unknown derivatives, aliases or
  stale alpha metadata should keep the ordinary path. Verify the
  same color, alpha and depth writes for AFAIL variants and later
  FIFO and display output. Compare the cost of building the tighter
  summary against saved shading and second passes.

### Receiver GIF copies and flare metadata posts

The [Android receiver](../../android/armsx2gs/gt4gs_replayer.cpp#L234)
scans each packet, copies it from the current stream record into the
GIF path buffer, then posts an offset/size command to MTGS.
`COPY_GS_PACKET_TO_MTGS` is zero in the vendored source, so this path
does not also copy the payload into the MTGS ring. The GS consumes
the path buffer later and retires its read amount. The receiver
releases its original record as soon as the record handler returns,
so eliminating the path-buffer copy requires a different ownership
contract. [MTGS completed packet publication](../../third_party/armsx2/pcsx2/MTGS.cpp#L1128)

- **Check whether receiver-side scanning is diagnostic-only.**
  In the current receiver source the scanner's progress feeds
  `s_gif_interleaved`, but the counter has no output or consumer
  in that translation unit. The scanner also resets alongside
  the path. Verify the optimized binary still executes the walk
  and that diagnostic builds do not rely on it, then consider
  removing or gating just this diagnostic scan. The actual GS
  parser and earlier EE acceptance/SIGNAL handling are separate
  and need to remain in order. Use a split/interleaved GIF
  parity fixture and compare CPU at the receiver.
- **Count metadata allocation per tagged packet.** The
  [tagged branch](../../android/armsx2gs/gt4gs_replayer.cpp#L273)
  can post two MTGS callbacks around one GIF packet. The
  [callback implementation](../../third_party/armsx2/pcsx2/MTGS.cpp#L991)
  allocates an async call and signals work. Measure allocations,
  notifications and queue delay before trying one typed packet
  command carrying the generation and pixel. Set and reset
  trace state during the same ordered GS consume operation.
  Check ordinary packets, zero-length handling, reset, wrap,
  fragmented records and unsupported routes. An alternative
  that moves payload ownership instead would also have to keep
  each source alive until GS retirement and bound in-flight
  bytes. Try metadata first if allocations are the issue.
  [Linux SPSC publication and retirement](https://docs.kernel.org/6.2/core-api/circular-buffers.html)

### Descriptor fallback pressure

[ApplyTFXState](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L9969)
uses dirty-only updates for push descriptors. On the fallback route,
it allocates and initializes a fresh texture set when bindings change.
[The frame pool](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L1693)
already grows in chunks and resets retired pools, so distinguish
first-heavy-frame pool growth from recurring per-set allocation.

If the current driver resolves to the fallback and recurring set
allocation shows in GS samples, count repeated complete binding tuples
within each frame resource lifetime. Try reusing immutable sets for
those tuples inside that same lifetime. Key on layout, descriptor
type, image view identity, declared layout and sampler. Preserve view
lifetimes through fence retirement and clear the lookup with pool
reset. Keep feedback/ROV and utility layouts distinct. Compare
allocation and write counts, forced restarts, and CPU/GPU frame
times. On a driver already using push descriptors, profile dirty
push frequency independently before changing it.
[Khronos descriptor and buffer management](https://docs.vulkan.org/samples/latest/samples/performance/descriptor_management/README.html)

### GPU spin as a readback diagnostic

[The Vulkan readback submit](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L9465)
can activate the existing opt-in GPU spin heuristic for subsequent
submissions. This happens only on the submit-for-readback path.
[The download](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSTextureVK.cpp#L1044)
also has paths that find the fence complete or wait on an already
submitted fence. Measure the share of each before treating spin as
an intervention for all readbacks. The heuristic uses recent GPU
work patterns, so it cannot explain the first cold stall merely
because it helps a later read in the burst.

Use a one-switch comparison only when GPU wake/ramp or CPU wake
delay is visible. Capture the actual readback route, GPU clocks
where exposed, useful GPU work, spin work, scheduler time and
present gaps. A short improvement can hide heat or power costs
on later laps. Preserve clock/fence ordering and compare a long
thermal bracket with the current setting. Check the CPU spin
option's actual call sites separately. It applies to some
execute-and-restart waits and is distinct from the host frame-clock
spin and the GPU keep-busy workload.
[Readback spin heuristic](../../third_party/armsx2/common/ReadbackSpinManager.cpp)
[Android ADPF thermal monitoring](https://developer.android.com/games/optimize/adpf)

### Command-buffer retirement under readback bursts

The renderer has three Vulkan command-resource slots.
[Slot activation](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L2785)
waits on an older fence before recycling the command pool and its
descriptor pools. The code excludes that wait from
`GSPerfMon::GpuBlockingWaits`. A low value in that counter therefore
does not establish that recording never waited for a prior submit.
FIFO and stream-buffer pressure can generate several submissions
inside one displayed frame, so count live slots by submit ID.

The existing [proactive readback kick](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L10310)
already checks that the next slot has retired before moving work
forward. Log reason, offered/accepted kick counts and fence age,
then separate reuse waits from explicit readback waits, upload
space waits and present backpressure. If reuse dominates, compare
fewer avoidable mid-frame submissions first. A larger slot count is
a separate tradeoff in peak live resources and input-to-display
age. Keep the guest queue limits and swapchain size fixed for that
comparison, and preserve all per-slot fence lifetimes.
[Khronos fence-based resource reuse](https://docs.vulkan.org/samples/latest/samples/performance/wait_idle/README.html)

### Match parity coverage to the optimization

- **Renderer-only candidates.** The
  [fixed-stream parity tool](../../android/tools/compare_gs_parity.py)
  requires frame boundaries and compares packet IDs, dimensions
  and hashes. FIFO comparison is optional. For any texture,
  overlap, feedback or readback change, require the expected
  nonzero FIFO count from fixture metadata and compare exact bytes
  at the tool's logged packet boundaries. Use a deliberate single
  reply or frame mismatch as a negative control. Replay holds input
  from upstream fixed, so it does not exercise guest decisions
  that depend on newly returned bytes.
- **Guest-facing changes.** Use same-input live comparisons after
  fixed-stream qualification. The
  [race comparator](../../android/tools/compare_bspec_simulation.py#L10)
  checks endpoints, clock advance and equal VBlank key sets. Two
  logs with the same interior missing rows can still pass. If an
  experiment requires every VBlank, also compare each key set with
  the full expected interval. Add exact IRQ, audio or SIF traces
  for changes those state digests cannot observe. The composed
  GS frame reader separately requires all requested ordinals.
- **Separate correctness capture from performance capture.** The
  [live hash path](../../android/armsx2gs/gt4gs_replayer.cpp#L378)
  obtains image snapshots. That can induce work and waits a normal
  play frame would not encounter. Run image and FIFO hashing for
  parity, then use matched low-overhead timing for pacing.
  For Vulkan lifetime changes, validation is an additional control
  for synchronization hazards, with same-input bytes still required.
  [Khronos synchronization validation guidance](https://docs.vulkan.org/tutorial/latest/ML_Inference/Vulkan_Compute_for_ML/06_synchronization.html)

### Prove which driver path an Android experiment exercised

[The Android host](../../android/armsx2gs/gt4gs_host.cpp#L892)
requests malisx2 as required when that override is set. The driver
rules subsequently use the loaded driver information and feature
bits to choose paths, so matching nominal GPU names or launch
settings does not establish matching renderer behavior.
[The Vulkan driver report](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L11176)
already exposes the loaded driver ID/name/info, enabled extensions,
feedback mode, descriptor mode, selected stream-ring memory type
and timing support. Reuse those resolved fields, or the corresponding
startup logs where report collection is unavailable.

For a settings or driver comparison, record the actual backend,
driver binary/build identity, effective option or selected route,
image scale and cache stamps alongside the APK identity, input
and trace coverage. Mark a fallback that did not engage the
intended route as an unsupported arm rather than a performance
result. When comparing drivers, start with independent compatible
driver caches and an equivalent warm-up. Module-cache hits and
pipeline-object/cache hits represent different work. Keep exact
output checks when a new driver selects a different feedback or
memory route. [Vulkan driver identification](https://docs.vulkan.org/refpages/latest/refpages/source/VkPhysicalDeviceDriverProperties.html)

### Upload ordering and same-submit hazards

[Texture update routing](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSTextureVK.cpp#L265)
already records ordinary texture uploads in an initialization buffer
when the texture has not been used in the current submit. A same-submit
texture update or render-target update stays in the draw buffer and
can end the pass. Where used, the initialization buffer is submitted
before the draw buffer on the same graphics queue. Moving an update
to that buffer can put it ahead of an older draw that needs the old
pixels. The fence-use check is therefore an ordering condition.
[Submit order](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L2567)

Count bytes, updates and pass closes by init versus in-order path.
For repeated in-order updates to one mip, check how often they form
a contiguous command run with no intervening consumers. A scoped
batch could keep the mip in transfer layout across compatible
regions and perform one final transition. Preserve writes that
overlap and do not combine them into a command that lacks defined
ordering. Include previously sampled targets, partial clears,
mipmap generation and upload-buffer wrap in parity controls.
If the main issue is GPU time omitted by the current draw-buffer
timers, instrument init work first. Consider transfer queues only
if useful overlap remains and the device exposes a suitable queue;
measure semaphore and ownership overhead.
[Khronos synchronization and texture streaming](https://docs.vulkan.org/tutorial/latest/Building_a_Simple_Engine/Advanced_Topics/Synchronization_and_Streaming.html)

### Generated VU register work after AOT selection

[The emitter](../../tools/vu_recomp/src/vurecomp.cpp#L941) initializes
normalized shadows for vector registers read by the program, updates
them after applicable raw or normalized writes, and localizes VI
registers. The raw architectural register values still matter at exits.
A candidate smaller than general register allocation is to avoid
initial shadow normalization for a register whose lanes are all
overwritten before any shadow use on every reachable path.

- Inspect AArch64 output for one sampled hot program first. The host
  optimizer may already remove the entry load and normalization when
  the overwrite is evident. If it does not, use conservative
  lane-level liveness through branches and delay slots, including
  same-instruction upper reads before a lower write and masked upper
  writes. A full overwrite on one path cannot eliminate a needed
  incoming value on another.
- Keep raw values, flags and the exact state at budget exit or
  interpreter handoff. Test budget exhaustion before the first write,
  partial destination masks, fallbacks and delayed branches alongside
  normal completion and XGKICK bytes. Measure instructions and spills
  as well as runtime. Removing one normalization can shift register
  pressure in either direction.
  [Emitter state and exit sequence](../../tools/vu_recomp/src/vurecomp.cpp#L966)
  [VU corpus differential controls](../../tools/vu_recomp/tests/corpus_differential_tests.cpp)
  [LLVM memory and alias analysis](https://www.llvm.org/docs/MemorySSA.html)

### GS texture hash memo hit cost

The [texture hash memo](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L10829)
is a 32-entry direct-mapped table. It verifies a matching key by
walking every referenced mip's pages and checking their write stamps.
Separately, [the block hash cache](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L135)
can reuse individual raw indexed blocks. [Write tracking](../../third_party/armsx2/pcsx2/GS/GSLocalMemory.h#L659)
deliberately overmarks in ambiguous cases. Clearing a block's dirty
bit after rehashing is not proof that an older window hash is valid.

- Measure key matches, slot collisions, page-walk counts and
  invalidations by unrelated writes before changing granularity.
  On a matching entry from the same memory identity, an unchanged
  global write sequence can skip the page walk. When that sequence
  has advanced, retain the page check. Verify the exact stamp
  captured on creation and keep memory replacement/reset behavior.
- If collisions dominate, test higher associativity independently
  of the sequence shortcut. If false invalidations dominate,
  first check whether the existing block cache already limits the
  rehash cost. Tighter per-block window validity needs persistent
  version evidence rather than dirty bits another lookup can clear.
  Check wrap and aliases, raw CPU stores, writebacks and mip
  windows through hash verification plus frame/FIFO parity.
  [LLVM compact hash table design](https://llvm.org/doxygen/DenseMap_8h.html)

### Shader width and register pressure

The [Vulkan feature enablement](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L638)
currently requests shaderFloat16 for its frame-generation option.
Device support, feature enablement and the actual generated SPIR-V
width are separate. The [TFX shader](../../third_party/armsx2/bin/resources/shaders/vulkan/tfx.glsl#L1523)
includes color wrapping, alpha masks, dither, truncation and 16/32-bit
destination math. Half precision cannot be applied broadly just
because a final color fits in 8 bits. For example binary16 does not
represent consecutive integers at the 16-bit color scale.

Start from a measured hot selector and its static register/spill
report. First consider reducing live ranges or eliminating unused
state without changing representation. If a width change is
promising, restrict it to a bounded intermediate whose complete
input domain and rounding can be checked. Test threshold, wrap,
negative values and interpolation, and verify the exact output
on that backend with the feature actually enabled. Keep depth,
destination feedback and framebuffer mask semantics in parity
coverage. A register-count change is a prediction until live
timing shows a benefit.
[Arm Mali Offline Compiler report fields](https://developer.arm.com/Tools%20and%20Software/Mali%20Offline%20Compiler)

### Exact FIFO reads from an untouched deferred clear

[Target resize](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L9656)
already carries a known clear value to a replacement texture instead
of copying pixels. By contrast, the general
[Vulkan download](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSTextureVK.cpp#L955)
ends the render pass, materializes a pending clear and copies the
rectangle. Count how often an exact read addresses a still-cleared
source after queued writes and overlap checks are resolved. Distinguish
that from a clear followed by a draw, or a combined source with mixed
local-memory and GPU-owned channels.

If this occurs in a costly route, start with one proven uniform
color format and full-valid source rectangle. Try filling the GS
local-memory region with the exact converted clear value while
preserving the destination write mask and the later FIFO packing.
The backend image can keep its deferred clear for subsequent draws.
Exclude depth, alpha-rescale, clipping, partial-valid and alias cases
until each is qualified. Test clear→read, clear→draw→read and pure
local-memory controls, and keep the original DMA completion ordering.
This is a narrow way to eliminate a readback, independently of
changing the timing of real image downloads.
[Vulkan clear-value rules](https://docs.vulkan.org/spec/latest/chapters/clears.html)

### Repeated exact reads and local-memory freshness

[InvalidateLocalMem](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSTextureCache.cpp#L6129)
already intersects a color request with the target's drawn-since-read
rectangle. A full read clears that rectangle and edge strips can trim
it. An interior read cannot generally be removed from one enclosing
rectangle. The depth path has a separate heuristic that can enlarge a
repeated read to the current drawn extent. GPU-owned flare reads
deliberately leave CPU freshness unchanged.

Count requested area, selected target area, exact downloaded bytes
and overlapping repeats before adding a separate FIFO cache. If
repeated interior reads are common, consider tracking current
local-memory coverage at bounded region or block granularity for
one format. Eligibility must include prior writes, channel completeness,
aliases, wrapped addresses and exact conversion identity. Validate
all subsequent GS consumers as well as the FIFO reply. An alternate
comparison for a predictable strip sequence is one larger ordered
snapshot versus several smaller exact downloads. Keep guest replies
at their original positions and invalidate the saved coverage on
any intervening observable write. Compare saved submissions against
extra bytes and tile traffic. A repeated request size alone does
not establish repeated pixels.
[Vulkan copy-region rules](https://docs.vulkan.org/spec/latest/chapters/copies.html)

### Shader-emulated filtering and duplicate taps

[TFX sample_color](../../third_party/armsx2/bin/resources/shaders/vulkan/tfx.glsl#L1287)
has a one-tap direct nearest branch. Other nearest states can
construct four identical coordinates and execute common unpack,
palette expansion and alpha logic in source, then keep only the
first color. The compiled shader may already discard redundant
work. Bilinear paths that require shader emulation calculate and
mix four taps after palette/alpha interpretation.

First inspect the SPIR-V and device shader report for the dominant
nearest paletted or emulated-wrap selector. If identical samples
or alpha work survive, specialize exactly one nearest tap using
the same coordinate transform and unpack rules. For a bilinear
candidate, count whether clamping produces coincident taps often
enough to outweigh shader branching and divergence. Preserve
the existing interpolation expression and output quantization
even if a sample is reused, since algebraic substitutions can
round differently. Hardware bilinear has its own precision and
cannot generally interpolate texture indices before palette
lookup. Compare boundary coordinates, mip/filter cases, palette
changes and alpha-tested pixels before comparing GPU time.
[Vulkan filtering and subtexel precision](https://docs.vulkan.org/spec/latest/chapters/textures.html)

### Generated mip-chain layout transitions

The [Vulkan mip generator](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSTextureVK.cpp#L499)
blits each level into the next and places both back in their
previous layout after every step. An intermediate mip therefore
returns to the common layout before being transitioned again as
the next blit's source. Generation already has a dirty flag and
runs at a texture-use boundary. Count how many chains and levels
are actually generated in warm races versus loading. Separate
generated levels from guest-supplied mip uploads.

If generation is material, test retaining the intermediate level
in transfer use and transitioning directly from transfer destination
to transfer source with the required write-to-read dependency.
Restore layouts once after the chain where legal. Keep the same
blits, source level, filter and format conversions. This isolates
barrier and command overhead before considering a compute mip
generator, which can round differently between levels. Compare
odd dimensions, one-pixel axes, uploads since last use, and
mip-selected draws. Verify every generated level and preserve
the final image layout. [Khronos runtime mip generation](https://docs.vulkan.org/samples/latest/samples/api/texture_mipmap_generation/README.html)

### Motegi producer lead versus GPU readiness

The [EE tracing generator](../../scripts/prepare_android_flare_trace.py#L39)
inserts a hook at descriptor construction. The
[hook](../../android/native/fifo_producer_trace.inc#L18) records caller,
source base, destination and extent for the three observed CT16
shapes. It does not observe the last source write. The earlier
38–56 ms median EE descriptor lead and 8–51 µs GS setup lead
therefore bound different parts of the pipeline.

Use an early producer hint first for work independent of pixel
contents, such as obtaining a format-compatible staging slot or
preparing the conversion pipeline. Give the hint a sequence and
validate the complete eventual transfer identity. Next trace the
last relevant source write through both renderer queues, the
first safe pass boundary, and when the actual copy begins. If it
becomes available before ordered FIFO service, a speculative copy
must still be discarded on any intervening overlapping writer or
descriptor mismatch and the exact path must remain available. If
there is no meaningful safe lead, prioritize reducing the work
ahead of service. Treat 12 reads as a possible batching cohort
only after proving which sources are ready before the earliest
guest reply is due.
[Vulkan submission order and memory dependencies](https://docs.vulkan.org/spec/latest/chapters/synchronization.html)

### Native-size intermediate effects at 2×

The [GS scaling classifier](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSRendererHW.cpp#L12855)
already has native-scaling heuristics with exclusions for overlapping
self-samples, mipmapping and indexed cases. There is also a much
narrower native colclip counter route. The caller requires a fresh
convert-and-resolve draw without destination alpha, feedback
barriers or a second pass. The Vulkan route may downsample the
depth target, draw at native size and resolve back with point
sampling. Those conversion passes can consume some of the savings.
[Counter draw qualifier](../../third_party/armsx2/pcsx2/GS/Renderers/HW/GSRendererHW.cpp#L11574)
[Vulkan native counter draw](../../third_party/armsx2/pcsx2/GS/Renderers/Vulkan/GSDeviceVK.cpp#L10366)

Count actual eligible and rejected draws on one measured expensive
effect. Compare complete chain cost: source convert, depth copy,
native draw, resolve and later consumers. Keep main rendering at
2× for the isolated comparison. First qualify a route that is
already native-grid in its sampled/observed semantics, or record a
visual change explicitly for an optional mode. A smaller target
alone does not prove equivalence for depth coverage, feedback,
field/camera changes or readbacks. Preserve the same guest-visible
FIFO and race state. [Khronos bandwidth guidance for tiled GPUs](https://docs.vulkan.org/guide/latest/tile_based_rendering_best_practices.html)
