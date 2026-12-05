# Retroid performance scratchpad

Keep GT4-dev at 2× with hybrid shader fallback, exact simulation timing, and accurate readback for unsupported flare routes.

## Order of attack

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
